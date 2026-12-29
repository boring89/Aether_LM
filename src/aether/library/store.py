"""Aether's library (M27): texts to read, searchable, outside the workspace.

One SQLite file. Each document keeps its source, language, title, address and
licence; its full text is stored compressed. Search uses an FTS5 index over the
title and the first part of the text (trigram tokens, so Chinese, Japanese and
Korean work without word segmentation). Queries shorter than three characters
fall back to the titles.
"""

from __future__ import annotations

import math
import random
import re
import sqlite3
import threading
import zlib
from pathlib import Path
from ..dbutil import close_when_idle

LEAD = 600  # indexed: the title and the opening; a trigram index costs about three times what it indexes
PART = 3000

SCHEMA = """
create table if not exists docs(
    id integer primary key, source text not null, lang text not null, title text not null,
    url text, license text, chars integer not null, body blob not null,
    unique(source, title));
create index if not exists docs_title on docs(title);
create index if not exists docs_source_lang on docs(source, lang, id);
create virtual table if not exists docs_fts using fts5(title, lead, tokenize='trigram', content='', contentless_delete=1);
create table if not exists sources(
    name text primary key, origin text, license text, file text, bytes integer, docs integer, added real);
"""


def parts(text: str, size: int = PART) -> list[str]:
    """Split at paragraph ends into pieces of about ``size`` characters."""
    pieces, current = [], ""
    for paragraph in text.split("\n"):
        if current and len(current) + len(paragraph) > size:
            pieces.append(current.strip())
            current = ""
        while len(paragraph) > size * 1.5:  # a wall of text without breaks
            pieces.append(paragraph[:size])
            paragraph = paragraph[size:]
        current += paragraph + "\n"
    if current.strip():
        pieces.append(current.strip())
    return pieces or [""]


class Library:
    def __init__(self, path: Path, readonly: bool = False):
        self.path = Path(path)
        self._lock = threading.Lock()
        if readonly:
            self.conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False, timeout=30)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=600)
            self.conn.executescript(SCHEMA)
            self.conn.execute("pragma journal_mode=wal")
            self._contentless()

    def _contentless(self) -> None:
        """Libraries built before 12-08 kept a copy of every lead in the index: index them again, without it."""
        sql = self.conn.execute("select sql from sqlite_master where name='docs_fts'").fetchone()[0]
        if "content=''" in sql:
            return
        with self.conn:
            self.conn.execute("drop table docs_fts")
            self.conn.executescript(SCHEMA)
            batch = []
            for doc_id, title, body in self.conn.execute("select id, title, body from docs"):
                batch.append((doc_id, title, zlib.decompress(body).decode()[:LEAD]))
                if len(batch) >= 5000:
                    self.conn.executemany("insert into docs_fts(rowid, title, lead) values (?,?,?)", batch)
                    batch = []
            self.conn.executemany("insert into docs_fts(rowid, title, lead) values (?,?,?)", batch)
        self.conn.execute("insert into docs_fts(docs_fts) values ('optimize')")

    def close(self) -> None:
        # 12-13: never under a query another thread is still running (see dbutil.close_when_idle)
        close_when_idle(self.conn, self._lock)

    # ------------------------------------------------------------------
    # Writing (the builder)
    # ------------------------------------------------------------------

    def add_many(self, rows: list[tuple]) -> int:
        """rows: (source, lang, title, url, license, text). Existing (source, title) pairs are replaced."""
        added = 0
        self._ranges = None  # Random's source ranges are recounted
        with self._lock, self.conn:
            for source, lang, title, url, license_, text in rows:
                old = self.conn.execute("select id from docs where source=? and title=?", (source, title)).fetchone()
                if old:
                    self.conn.execute("delete from docs where id=?", old)
                    self.conn.execute("delete from docs_fts where rowid=?", old)
                cursor = self.conn.execute(
                    "insert into docs(source, lang, title, url, license, chars, body) values (?,?,?,?,?,?,?)",
                    (source, lang, title, url, license_, len(text), zlib.compress(text.encode(), 6)))
                self.conn.execute("insert into docs_fts(rowid, title, lead) values (?,?,?)",
                                  (cursor.lastrowid, title, text[:LEAD]))
                added += 1
        return added

    def note_source(self, name: str, origin: str, license_: str, file: str, size: int) -> None:
        import time
        with self._lock, self.conn:
            count = self.conn.execute("select count(*) from docs where source=?", (name,)).fetchone()[0]
            self.conn.execute("insert or replace into sources values (?,?,?,?,?,?,?)",
                              (name, origin, license_, file, size, count, time.time()))

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def _brief(self, row) -> dict:
        return {"id": row[0], "source": row[1], "lang": row[2], "title": row[3], "chars": row[4],
                "parts": max(1, -(-row[4] // PART))}

    def search(self, query: str, lang: str | None = None, limit: int = 5) -> list[dict]:
        query = query.strip()
        if not query:
            return []
        terms = [t for t in re.split(r"[\s,，。、;；:：!?！？\"'()（）「」]+", query) if t]
        long_terms = [t for t in terms if len(t) >= 3]
        where_lang = "and d.lang=?" if lang else ""
        args_lang = [lang] if lang else []
        with self._lock:
            rows = self.conn.execute(  # the article named exactly so comes first
                f"select d.id, d.source, d.lang, d.title, d.chars from docs d where d.title = ? {where_lang} "
                f"order by d.chars desc limit ?", [query, *args_lang, limit]).fetchall()
            if long_terms and len(rows) < limit:
                match = " OR ".join('"' + t.replace('"', '""') + '"' for t in long_terms[:8])
                seen = {r[0] for r in rows}
                rows += [r for r in self.conn.execute(
                    f"select d.id, d.source, d.lang, d.title, d.chars from docs_fts f join docs d on d.id=f.rowid "
                    f"where docs_fts match ? {where_lang} order by bm25(docs_fts, 5.0, 1.0) limit ?",
                    [match, *args_lang, limit]).fetchall() if r[0] not in seen]
            if len(rows) < limit:  # short words: titles only
                seen = {r[0] for r in rows}
                for term in terms[:4]:
                    # 12-13 (long run): through the title index (0.1 s); left to itself sqlite scanned the
                    # whole 7.2 GB docs table, bodies and all, and one search took over 60 s
                    more = self.conn.execute(
                        f"select d.id, d.source, d.lang, d.title, d.chars from docs d indexed by docs_title "
                        f"where d.title like ? "
                        f"{where_lang} order by (d.title = ?) desc, length(d.title) limit ?",
                        [f"%{term}%", *args_lang, term, limit]).fetchall()
                    rows += [r for r in more if r[0] not in seen and not seen.add(r[0])]
        if not rows and re.fullmatch(r"[\u3400-\u9fff]{5,}", query):
            # 12-17: Chinese is not split into words, so a compound such as 熔岩流長度 or 台藏塔收分 matches nothing;
            # its first four or three characters often do (熔岩流 → 卡涅赫基里熔岩流, 熔岩; 台藏塔 → 台藏塔遺址)
            return self.search(query[:4], lang, limit) or self.search(query[:3], lang, limit)
        return [self._brief(r) for r in rows[:limit]]

    def find_in(self, doc_id: int, query: str, limit: int = 3) -> list[dict]:
        """12-29: the parts of one long document that hold the most of the query's words. Only a book's title and
        opening are indexed, so a goal about what happens inside a novel (goals 67, 69, 70, all Pride and
        Prejudice) searched three times, found nothing, and was dropped. Words weigh by how rare they are in it."""
        terms = {t.lower() for t in re.split(r"[^\w\u3400-\u9fff]+", query) if len(t) >= 3}
        with self._lock:
            row = self.conn.execute("select id, source, lang, title, chars, body from docs where id=?",
                                    (int(doc_id),)).fetchone()
        if row is None or not terms:
            return []
        text = zlib.decompress(row[5]).decode()
        # 12-29: one of the words must be a name in it (Darcy, Lydia), or a goal on search neutrality read part 118
        # of Pride and Prejudice for "subjective" and "bias", words rare there and so weighed high
        if not any(self._a_name(text, t) for t in terms):
            return []
        pieces = [p.lower() for p in parts(text)]
        found = {t: {i for i, p in enumerate(pieces) if t in p} for t in terms}
        weight = {t: math.log((len(pieces) + 1) / (len(where) + 0.5)) for t, where in found.items()
                  if where and len(where) <= max(1, len(pieces) // 2)}  # a word on every other page finds nothing
        if not weight:
            return []
        scored = []
        for i in range(len(pieces)):
            have = [t for t in weight if i in found[t]]
            if len(have) >= min(2, len(weight)):
                scored.append((sum(weight[t] for t in have), i))
        scored.sort(reverse=True)
        return [dict(self._brief(row[:5]), part=i + 1, score=round(s, 2)) for s, i in scored[:limit]]

    @staticmethod
    def _a_name(text: str, term: str, least: int = 10) -> bool:
        """A word used often in the text and nearly always with a capital: a person or a place in it."""
        found = re.findall(rf"\b{re.escape(term)}\b", text, re.I)
        return len(found) >= least and sum(1 for w in found if w[:1].isupper()) >= 0.9 * len(found)

    def leads(self, ids: list[int], chars: int = 400) -> list[dict]:
        """12-18: briefs with each one's opening text, in the order given (for reranking)."""
        out = []
        with self._lock:
            for doc_id in ids:
                row = self.conn.execute("select id, source, lang, title, chars, body from docs where id=?",
                                        (int(doc_id),)).fetchone()
                if row:
                    out.append(dict(self._brief(row), lead=zlib.decompress(row[5]).decode()[:chars]))
        return out

    def read(self, doc_id: int, part: int = 1) -> dict | None:
        with self._lock:
            row = self.conn.execute("select id, source, lang, title, chars, url, license, body from docs where id=?",
                                    (doc_id,)).fetchone()
        if row is None:
            return None
        pieces = parts(zlib.decompress(row[7]).decode())
        part = max(1, min(part, len(pieces)))
        return {**self._brief(row[:5]), "parts": len(pieces), "part": part, "url": row[5], "license": row[6],
                "text": pieces[part - 1]}

    def random(self, lang: str | None = None, min_chars: int = 2000, rng: random.Random | None = None) -> dict | None:
        """A source first, then a document in it: the big dumps do not drown the chosen articles and the books."""
        rng = rng or random.Random()
        with self._lock:
            if getattr(self, "_ranges", None) is None:
                self._ranges = self.conn.execute(
                    "select source, lang, min(id), max(id) from docs group by source, lang").fetchall()
            ranges = [r for r in self._ranges if not lang or r[1] == lang]
            groups: dict[str, list] = {}  # the chosen articles, in all their languages, count as one source
            for r in ranges:
                groups.setdefault("chosen" if r[0].endswith("wiki-chosen") else r[0], []).append(r)
            for _ in range(30):
                if not groups:
                    return None
                source, doc_lang, low, high = rng.choice(groups[rng.choice(sorted(groups))])
                row = self.conn.execute(
                    "select id, source, lang, title, chars from docs where id>=? and id<=? and source=? and lang=?"
                    " and chars>=? order by id limit 1",
                    [rng.randint(low, high), high, source, doc_lang, min_chars]).fetchone()
                if row:
                    return self._brief(row)
        return None

    def stats(self) -> dict:
        with self._lock:
            by_lang = dict(self.conn.execute("select lang, count(*) from docs group by lang").fetchall())
            sources = [dict(zip(("name", "origin", "license", "file", "bytes", "docs"), r[:6]))
                       for r in self.conn.execute("select * from sources order by name")]
        return {"documents": sum(by_lang.values()), "by_language": by_lang, "sources": sources}
