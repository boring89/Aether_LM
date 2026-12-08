"""Filling the library (M27). Run by the user or by Claude, never by Aether: Aether has no network.

    python -m aether.library dump <file.xml.bz2> <source> <lang>     a Wikimedia dump
    python -m aether.library wiki <topics.txt> <langs>                chosen articles from Wikipedia's API
    python -m aether.library gutenberg <books.txt>                    public-domain books
    python -m aether.library stats
"""

from __future__ import annotations

import bz2
import http.client
import json
import multiprocessing
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from ..config.settings import DATA_DIR
from .store import Library
from .wikitext import clean

PATH = DATA_DIR / "library" / "library.db"
AGENT = "aether-library/0.1 (personal offline reading; low rate)"
WIKI_LICENSE = "CC BY-SA 4.0"
MIN_CHARS = 400
REDIRECT = re.compile(r"^#(redirect|重定向|转到|轉到|넘겨주기|weiterleitung|redirection|redirección|перенаправление)", re.I)
DISAMBIGUATION = re.compile(r"\{\{\s*(disambig|dab|消歧义|消歧義|disambiguation|동음이의|begriffsklärung|homonymie)",
                            re.I)


def _page(args: tuple) -> tuple | None:
    title, text, source, lang, base = args
    if not text or REDIRECT.match(text.lstrip()) or DISAMBIGUATION.search(text[:3000]):
        return None
    body = clean(text)
    if len(body) < MIN_CHARS:
        return None
    return (source, lang, title, base + urllib.parse.quote(title.replace(" ", "_")), WIKI_LICENSE, body)


def pages(path: Path, source: str, lang: str):
    """(title, wikitext) of the main-namespace pages in a dump, streamed."""
    base = f"https://{'simple' if source.startswith('simple') else lang}.{_project(source)}.org/wiki/"
    with bz2.open(path, "rb") as fh:
        ns = ""
        for event, element in ET.iterparse(fh, events=("start", "end")):
            if event == "start":
                if not ns and element.tag.startswith("{"):
                    ns = element.tag.split("}")[0] + "}"
                continue
            if element.tag == ns + "page":
                if element.findtext(ns + "ns") == "0":
                    yield (element.findtext(ns + "title") or "", element.findtext(f"{ns}revision/{ns}text") or "",
                           source, lang, base)
                element.clear()


def _project(source: str) -> str:
    for project in ("wiktionary", "wikibooks", "wikiquote", "wikisource"):
        if source.endswith(project):
            return project
    return "wikipedia"


def _hant(rows: list[tuple]) -> list[tuple]:
    """Chinese sources in Traditional characters: the user reads and searches in them."""
    if not rows or rows[0][1] != "zh":
        return rows
    from .hant import to_hant
    titles = to_hant([r[2] for r in rows])
    bodies = to_hant([r[5] for r in rows])
    return [(r[0], r[1], t, r[3], r[4], b) for r, t, b in zip(rows, titles, bodies)]


def dump(path: Path, source: str, lang: str, library: Library, batch: int = 2000) -> int:
    started, total, buffer = time.time(), 0, []
    with multiprocessing.Pool(max(1, multiprocessing.cpu_count() - 2)) as pool:
        for row in pool.imap(_page, pages(path, source, lang), chunksize=64):
            if row:
                buffer.append(row)
            if len(buffer) >= batch:
                total += library.add_many(_hant(buffer))
                buffer = []
                print(f"\r{source}: {total} documents ({time.time() - started:.0f}s)", end="", flush=True)
        total += library.add_many(_hant(buffer))
    library.note_source(source, f"https://dumps.wikimedia.org/{source}/latest/{path.name}", WIKI_LICENSE,
                        path.name, path.stat().st_size)
    print(f"\r{source}: {total} documents ({time.time() - started:.0f}s)")
    return total


def _fetch(url: str, timeout: float = 120, tries: int = 6, sleep=time.sleep) -> bytes:
    """Fetch politely: on 429, 5xx or a cut-off read, wait (Retry-After, else a growing pause) and try again."""
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500 or attempt == tries - 1:
                raise
            wait = exc.headers.get("Retry-After") if exc.headers else None
            sleep(float(wait) if wait and wait.isdigit() else 30.0 * 2 ** attempt)
        except (http.client.IncompleteRead, urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == tries - 1:
                raise
            sleep(10.0 * 2 ** attempt)
    raise OSError(f"could not fetch {url}")


def _get(url: str) -> dict:
    return json.loads(_fetch(url, timeout=60))


def wiki(topics: list[str], langs: list[str], library: Library, pause: float = 2.0) -> int:
    """English topic titles; their articles in each language, through the language links."""
    total = 0
    for topic in topics:
        links = {"en": topic}
        try:
            data = _get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                {"action": "query", "prop": "langlinks", "titles": topic, "lllimit": 500, "redirects": 1,
                 "format": "json"}))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            print(f"{topic}: {exc}")
            continue
        for page in data.get("query", {}).get("pages", {}).values():
            links["en"] = page.get("title", topic)
            links.update({l["lang"]: l["*"] for l in page.get("langlinks", [])})
        time.sleep(pause)
        rows = []
        for lang in langs:
            title = links.get(lang)
            if not title:
                continue
            params = {"action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "redirects": 1,
                      "format": "json"}
            if lang == "zh":
                params["variant"] = "zh-tw"
            try:
                data = _get(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params))
            except (OSError, http.client.HTTPException, ValueError) as exc:
                print(f"  {lang}:{title}: {exc}")
                continue
            for page in data.get("query", {}).get("pages", {}).values():
                text = re.sub(r"\n={2,}\s*(References|External links|See also|Notes)\s*={2,}.*", "",
                              page.get("extract") or "", flags=re.S)
                text = re.sub(r"\n(={2,})\s*(.*?)\s*\1", r"\n\n\2", text).strip()
                if len(text) >= MIN_CHARS:
                    rows.append((f"{lang}wiki-chosen", lang, page["title"],
                                 f"https://{lang}.wikipedia.org/wiki/" + urllib.parse.quote(page["title"]),
                                 WIKI_LICENSE, text))
            time.sleep(pause)
        total += library.add_many(rows)
        print(f"{topic}: {len(rows)} languages")
    for lang in langs:
        library.note_source(f"{lang}wiki-chosen", f"https://{lang}.wikipedia.org/w/api.php", WIKI_LICENSE, "", 0)
    return total


GUTENBERG_START = re.compile(r"\*\*\* ?START OF (THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*", re.I)
GUTENBERG_END = re.compile(r"\*\*\* ?END OF (THE|THIS) PROJECT GUTENBERG EBOOK", re.I)


def gutenberg(books: list[tuple[int, str]], library: Library, raw: Path, pause: float = 2.0) -> int:
    """books: (ebook number, language). The texts are kept under ``raw`` as downloaded."""
    total = 0
    raw.mkdir(parents=True, exist_ok=True)
    for number, lang in books:
        target = raw / f"pg{number}.txt"
        if not target.exists():
            try:
                data = _fetch(f"https://www.gutenberg.org/cache/epub/{number}/pg{number}.txt")
            except (OSError, http.client.HTTPException) as exc:
                print(f"pg{number}: {exc}")
                continue
            finally:
                time.sleep(pause)
            target.write_bytes(data)
        text = target.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        title = re.search(r"^Title:\s*(.+)$", text, re.M)
        author = re.search(r"^Author:\s*(.+)$", text, re.M)
        start, end = GUTENBERG_START.search(text), GUTENBERG_END.search(text)
        body = text[start.end() if start else 0:end.start() if end else len(text)].strip()
        name = (title.group(1).strip() if title else f"Gutenberg {number}") + (
            f" ({author.group(1).strip()})" if author else "")
        total += library.add_many([("gutenberg", lang, name, f"https://www.gutenberg.org/ebooks/{number}",
                                    "Public domain in the USA (Project Gutenberg)", body)])
        print(f"pg{number} [{lang}] {name}: {len(body)} chars")
    library.note_source("gutenberg", "https://www.gutenberg.org", "Public domain in the USA", str(raw),
                        sum(p.stat().st_size for p in raw.glob("pg*.txt")))
    return total


def main(argv: list[str]) -> int:
    library = Library(PATH)
    try:
        if argv[:1] == ["dump"] and len(argv) == 4:
            dump(Path(argv[1]), argv[2], argv[3], library)
        elif argv[:1] == ["wiki"] and len(argv) == 3:
            topics = [t.strip() for t in Path(argv[1]).read_text().splitlines() if t.strip() and not t.startswith("#")]
            wiki(topics, argv[2].split(","), library)
        elif argv[:1] == ["gutenberg"] and len(argv) == 2:
            books = [(int(line.split()[0]), line.split()[1]) for line in Path(argv[1]).read_text().splitlines()
                     if line.strip() and not line.startswith("#")]
            gutenberg(books, library, PATH.parent / "raw" / "gutenberg")
        elif argv[:1] == ["stats"]:
            print(json.dumps(library.stats(), ensure_ascii=False, indent=1))
        else:
            print(__doc__)
            return 2
    finally:
        library.close()
    return 0
