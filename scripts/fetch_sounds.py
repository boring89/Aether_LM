#!/usr/bin/env python3
"""Fill Aether's sound library (M31). Written 12-11 and run that day on the user's word (they chose hearing and composing).

    .venv/bin/python scripts/fetch_sounds.py --local /System/Library/Sounds     # no network: copies
    .venv/bin/python scripts/fetch_sounds.py --commons 800 --nasa 200            # the planned ~1000

Every sound is cut to its first 30 s and encoded as mono AAC (.m4a) at 64 kbps, all offline with macOS's
own tools: the hearing helper's ``cut`` keeps the first 30 s as PCM (``afconvert`` can skip a start but
cannot stop early), then ``afconvert -f m4af -d aac -b 64000 -c 1 --mix`` encodes it. That is about
240 KB a sound, so 1000 sounds are near 0.25 GB; ``--max-mb`` stops it (default 400).

Sources are open: Wikimedia Commons featured and quality sounds, birdsong and music (CC BY / CC BY-SA /
public domain; licence, author, title and description are kept) and NASA's image-and-video library
(audio, public domain). macOS cannot decode Ogg Vorbis or Opus, which is most of Commons, so for those
the MP3 transcode Commons keeps beside every Ogg file is fetched instead
(``.../commons/transcoded/a/ab/Name.ogg/Name.ogg.mp3``); MP3, FLAC and WAV originals are fetched as they
are. Only the start of an MP3 is downloaded (a cut MP3 still plays), and lossless originals over 60 MB
are passed over. The requests carry a generic client name and nothing about the user, with a pause
between them. Already-fetched sounds (by URL) are skipped, so it can be stopped and run again.
"""

from __future__ import annotations

import argparse
import html
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aether.config import settings  # noqa: E402
from aether.hearing.library import SoundLibrary  # noqa: E402
from aether.perception.hearing import HearingKit  # noqa: E402
from aether.perception.vision import PerceptionError  # noqa: E402

HEADERS = {"User-Agent": "AetherLM-sound-library/0.1 (offline learning library; small batches)"}
PAUSE = 2.0           # seconds between requests, to be gentle (1 s met a 429 from Commons, 12-11)
SECONDS = 30.0        # each sound is cut to its first 30 s
BITRATE = 64000       # AAC, mono
MP3_BYTES = 4_000_000  # 30 s of MP3 is ~1.2 MB at 320 kbps; the rest of a long file is never fetched
LOSSLESS_MAX = 60_000_000
AUDIO_SUFFIXES = (".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".aifc", ".caf", ".flac")
DEFAULT_DIR = settings.DATA_DIR / "sounds"

COMMONS_CATEGORIES = (  # missing or empty categories simply yield nothing
    "Featured_sounds", "Quality_sounds", "Bird_vocalizations", "Audio_files_of_birds",
    "Audio_files_of_animals", "Audio_files_of_classical_music", "Audio_files_of_music",
    "Audio_files_of_folk_music", "Audio_files_of_jazz", "Audio_files_of_nature", "Field_recordings",
)
NASA_QUERIES = ("apollo", "launch", "sonification", "voyager", "mission control", "space station", "mars",
                "juno", "saturn", "sun", "rocket", "earth")


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def open_licence(licence: str) -> bool:
    """Creative Commons or public domain; nothing marked non-commercial or no-derivatives is wanted."""
    return bool(re.search(r"\bCC\b|CC[- ]?(BY|0)|Public domain|\bPD\b|PD-", licence or "", re.I)) and \
        not re.search(r"\bNC\b|\bND\b", licence or "")


def commons_audio_url(url: str) -> str | None:
    """A URL macOS can decode for a Commons file: MP3/FLAC/WAV as they are, the MP3 transcode for Ogg/Opus.

    https://upload.wikimedia.org/wikipedia/commons/a/ab/Name.ogg
      -> https://upload.wikimedia.org/wikipedia/commons/transcoded/a/ab/Name.ogg/Name.ogg.mp3"""
    parts = urlsplit(url)
    path = parts.path
    suffix = Path(unquote(path)).suffix.lower()
    if suffix in (".mp3", ".flac", ".wav"):
        return url
    if suffix not in (".ogg", ".oga", ".opus"):
        return None  # midi, webm, video and the like
    m = re.match(r"(/wikipedia/commons)/([0-9a-f]/[0-9a-f]{2})/([^/]+)$", path)
    if not m:
        return None
    name = m.group(3)
    return f"{parts.scheme}://{parts.netloc}{m.group(1)}/transcoded/{m.group(2)}/{name}/{name}.mp3"


def nasa_audio_url(assets: list[str]) -> str | None:
    """From a NASA item's asset list, the file to fetch: a ~128k MP3 if there is one, else any MP3, M4A or WAV."""
    links = [a for a in assets if isinstance(a, str)]
    for pattern in (r"~128k\.mp3$", r"\.mp3$", r"\.m4a$", r"\.wav$"):
        for link in links:
            if re.search(pattern, link, re.I):
                return link.replace("http://", "https://", 1)
    return None


def title_of(commons_title: str) -> str:
    return commons_title.removeprefix("File:").rsplit(".", 1)[0].replace("_", " ")


def suffix_of(url: str) -> str:
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower()
    return suffix if suffix in AUDIO_SUFFIXES else ".mp3"


class Filler:
    def __init__(self, library: SoundLibrary, kit: HearingKit, max_mb: float, seconds: float = SECONDS):
        self.library, self.kit, self.max_mb, self.seconds = library, kit, max_mb, seconds
        self.added = 0

    def full(self) -> bool:
        return self.library.stats()["mb"] >= self.max_mb

    def convert(self, source: Path, target: Path) -> float:
        """The first ``seconds`` of ``source`` as mono AAC in ``target``; its duration."""
        with tempfile.TemporaryDirectory() as tmp:
            pcm = Path(tmp) / "cut.caf"
            self.kit.cut(source, pcm, self.seconds)
            done = subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", str(BITRATE), "-c", "1", "--mix",
                                   str(pcm), str(target)], capture_output=True, text=True, timeout=120)
            if done.returncode != 0:
                target.unlink(missing_ok=True)
                raise PerceptionError("CONVERT_FAILED", (done.stderr or done.stdout).strip()[-300:])
        return float(self.kit.info(target)["duration"])

    def add_file(self, path: Path, **meta) -> None:
        try:
            if self.library.add(path, convert=self.convert, **meta) is not None:
                self.added += 1
        except (PerceptionError, subprocess.TimeoutExpired, KeyError, ValueError) as exc:
            print(f"  skipped {meta.get('title')}: {exc}", file=sys.stderr)

    def add_url(self, fetch: str, session, limit: int | None = None, **meta) -> None:
        """Fetch (at most ``limit`` bytes of) a sound and add it; ``meta['url']`` (where it is catalogued) defaults to ``fetch``."""
        import requests

        meta.setdefault("url", fetch)
        if self.library.has_url(meta["url"]):
            return
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"sound{suffix_of(fetch)}"
            for attempt in range(4):  # "too many requests" (429) or busy (503): wait as asked, then again
                try:
                    with session.get(fetch, headers=HEADERS, timeout=60, stream=True) as reply:
                        if reply.status_code in (429, 503) and attempt < 3:
                            wait = reply.headers.get("Retry-After", "")
                            time.sleep(min(300.0, float(wait)) if wait.isdigit() else 30.0 * (attempt + 1))
                            continue
                        reply.raise_for_status()
                        got = 0
                        with path.open("wb") as out:
                            for chunk in reply.iter_content(64 * 1024):
                                out.write(chunk)
                                got += len(chunk)
                                if limit and got >= limit:
                                    break
                    break
                except requests.RequestException as exc:
                    print(f"  failed {fetch}: {exc}", file=sys.stderr)
                    return
            self.add_file(path, **meta)
        time.sleep(PAUSE)


def local(filler: Filler, folder: Path) -> None:
    for path in sorted(Path(folder).rglob("*")):
        if path.suffix.lower() in AUDIO_SUFFIXES and not filler.full():
            filler.add_file(path, title=path.stem, description=path.parent.name, source="local",
                            license="local copy", url=f"file://{quote(str(path))}")


def commons(filler: Filler, count: int, session) -> None:
    api = "https://commons.wikimedia.org/w/api.php"
    start = filler.added
    for category in COMMONS_CATEGORIES:
        cont: dict = {}
        while filler.added - start < count and not filler.full():
            params = {"action": "query", "format": "json", "generator": "categorymembers", "gcmtype": "file",
                      "gcmtitle": f"Category:{category}", "gcmlimit": 50, "prop": "imageinfo",
                      "iiprop": "url|size|mime|mediatype|extmetadata", **cont}
            data = session.get(api, params=params, headers=HEADERS, timeout=60).json()
            for page in (data.get("query") or {}).get("pages", {}).values():
                info = (page.get("imageinfo") or [{}])[0]
                if info.get("mediatype") not in (None, "AUDIO") or not info.get("url"):
                    continue
                meta = info.get("extmetadata") or {}
                licence = plain((meta.get("LicenseShortName") or {}).get("value", ""))
                url = commons_audio_url(info["url"])
                if not url or not open_licence(licence):
                    continue
                lossless = url == info["url"] and not url.lower().endswith(".mp3")
                if lossless and (info.get("size") or 0) > LOSSLESS_MAX:
                    continue
                author = plain((meta.get("Artist") or {}).get("value", ""))[:80]
                filler.add_url(url, session, limit=None if lossless else MP3_BYTES,
                               title=title_of(page["title"]),
                               description=plain((meta.get("ImageDescription") or {}).get("value", ""))[:1500],
                               source="commons", license=f"{licence}; {author}" if author else licence,
                               url=info.get("descriptionurl") or info["url"])
                if filler.added - start >= count or filler.full():
                    return
            if "continue" not in data:
                break
            cont = data["continue"]
            time.sleep(PAUSE)


def nasa(filler: Filler, count: int, session) -> None:
    start = filler.added
    for query in NASA_QUERIES:
        for page in range(1, 4):
            data = session.get("https://images-api.nasa.gov/search", params={"q": query, "media_type": "audio",
                                                                             "page": page}, headers=HEADERS,
                               timeout=60).json()
            items = data.get("collection", {}).get("items", [])
            if not items:
                break
            for item in items:
                meta = (item.get("data") or [{}])[0]
                nasa_id = meta.get("nasa_id", "")
                if not item.get("href") or filler.library.has_url(f"nasa:{nasa_id}"):
                    continue
                try:
                    assets = session.get(item["href"], headers=HEADERS, timeout=60).json()
                except ValueError:
                    continue
                url = nasa_audio_url(assets if isinstance(assets, list) else [])
                if url:
                    filler.add_url(url, session, limit=MP3_BYTES if url.lower().endswith(".mp3") else LOSSLESS_MAX,
                                   title=meta.get("title", "NASA audio")[:200],
                                   description=plain(meta.get("description", ""))[:1500], source="nasa",
                                   license="public domain (NASA)", url=f"nasa:{nasa_id}" if nasa_id else url)
                if filler.added - start >= count or filler.full():
                    return
                time.sleep(PAUSE)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local", type=Path, help="copy sounds from a local folder (no network)")
    parser.add_argument("--commons", type=int, default=800)
    parser.add_argument("--nasa", type=int, default=200)
    parser.add_argument("--max-mb", type=float, default=400.0)
    parser.add_argument("--seconds", type=float, default=SECONDS, help="keep this much of each sound")
    parser.add_argument("--into", type=Path, default=DEFAULT_DIR)
    args = parser.parse_args()
    library = SoundLibrary(args.into)
    filler = Filler(library, HearingKit(timeout=120), args.max_mb, args.seconds)
    if args.local:
        local(filler, args.local)  # --local alone never touches the network
    else:
        import requests
        session = requests.Session()
        if args.commons:
            commons(filler, args.commons, session)
        if args.nasa:
            nasa(filler, args.nasa, session)
    print(f"added {filler.added}; library now {library.stats()}")
    library.close()


if __name__ == "__main__":
    main()
