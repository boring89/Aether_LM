#!/usr/bin/env python3
"""Fill Aether's video library (M35). Written 12-11; the user approved a library of about 300 clips (~1 GB).

    .venv/bin/python -u scripts/fetch_videos.py --commons 3 --nasa 2 --root /some/scratch/folder   # a small try
    .venv/bin/python -u scripts/fetch_videos.py --commons 220 --nasa 80                             # the planned ~300

Every clip is its source's first minute, re-encoded to H.264 at 480 lines (CRF 28, ``veryfast``) with
mono 64 kbps AAC and ``+faststart``: ``VideoKit.clip`` from ``aether.perception.video`` when it is there,
else the same ffmpeg command here. ffmpeg reads the source straight from its https URL with ``-t 60``, so
only about the first minute of each file is transferred, never the whole of a long film. ``--max-mb``
stops it (default 1200).

Sources are open: Wikimedia Commons videos found by search over many topics (nature, cities, crafts,
sport, dance, machines, science, space, festivals, music...), keeping only CC0 / CC BY / CC BY-SA /
public domain (licence, author, title and description are kept; a 480p or 360p transcode is read when
Commons has one, else the original if under 300 MB), and NASA's image-and-video library (public domain;
the smallest MP4 rendition with at least 360 lines). Clips under 4 s are passed over. The requests carry
a generic client name and nothing about the user, with a pause between them; a "too many requests"
(429) or busy (503) answer is waited out (Retry-After when given, else a growing back-off). Clips already
in the catalogue (by URL) are skipped, and ``--commons``/``--nasa`` are totals for the library (clips
already there count), so it can be stopped and the same command run again.
"""

from __future__ import annotations

import argparse
import inspect
import json
import math
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aether.config import settings  # noqa: E402
from aether.video.library import VideoLibrary  # noqa: E402
from fetch_sounds import open_licence, plain  # noqa: E402  (the same licence check as the sound library)

USER_AGENT = "AetherLM-video-library/0.1 (offline learning library; small batches)"
HEADERS = {"User-Agent": USER_AGENT}
PAUSE = 2.0             # seconds between requests, to be gentle (1 s met a 429 from Commons, 12-11)
SECONDS = 60.0          # each clip is cut to its first minute
HEIGHT = 480
MIN_SECONDS = 4.0       # shorter clips are hardly a scene
ORIGINAL_MAX = 300_000_000  # a Commons original without a small transcode is read only if under this
MAX_SOURCE_MINUTES = 20
MAX_HOURS = 6.0         # a "video" longer than this is most likely broken metadata
MAX_BITRATE = 60_000_000  # bits/s; anything above is not a sensible source to stream from
MIN_LINES = 360
DEFAULT_DIR = settings.DATA_DIR / "videos"

COMMONS_TOPICS = (
    "animals", "birds", "insects", "ocean waves", "river", "waterfall", "weather", "clouds", "volcano", "forest",
    "city street", "traffic", "market", "people working", "craft", "blacksmith", "pottery", "sport", "football",
    "dance", "machine", "train", "cooking", "science experiment", "chemistry", "timelapse", "astronomy",
    "microscopy", "children playing", "festival", "musical performance", "orchestra", "fish", "snow",
)
NASA_QUERIES = ("earth from space", "rocket launch", "aurora", "hurricane", "space station", "astronaut",
                "mars rover", "solar flare", "moon", "galaxy", "clouds", "ocean", "volcano", "aircraft",
                "timelapse", "spacewalk")
NASA_ORDER = ("mobile", "preview", "small", "medium", "large", "orig")  # roughly smallest first


# ---------------------------------------------------------------------- pure helpers (tested)

def clean_title(commons_title: str) -> str:
    """'File:Ocean_surface_waves_09.ogv' -> 'Ocean surface waves 09'."""
    name = commons_title.removeprefix("File:")
    name = re.sub(r"\.(webm|ogv|ogg|mp4|mpg|mpeg|mov|m4v|avi)$", "", name, flags=re.I)
    return re.sub(r"\s+", " ", name.replace("_", " ")).strip()


def strip_query(url: str) -> str:
    """Commons adds ``?utm_source=...`` to file URLs; drop it."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def choose_derivative(info: dict) -> str | None:
    """The URL to read for a Commons video: a 480p transcode (else 360p), the lighter if there are two; else
    the smallest transcode above 480p; else the largest from 240p; else the original if under ORIGINAL_MAX;
    else None. Transcodes come first because upload.wikimedia.org answers a script's request for most
    video originals with a standing 429 ("use thumbnail sizes"), measured 12-11, while transcodes are served."""
    derivatives = [d for d in info.get("derivatives") or [] if d.get("src") and d.get("transcodekey")]

    def lines(d):  # the transcode's nominal size ("480p..."); the real height differs for wide or tall frames
        m = re.match(r"(\d+)p", d.get("transcodekey") or "")
        return int(m.group(1)) if m else int(d.get("height") or 0)

    def light(d):
        return d.get("bandwidth") or math.inf

    for wanted in (480, 360):
        same = [d for d in derivatives if lines(d) == wanted]
        if same:
            return min(same, key=light)["src"]
    above = [d for d in derivatives if lines(d) > 480]
    if above:
        return min(above, key=lambda d: (lines(d), light(d)))["src"]
    below = [d for d in derivatives if 240 <= lines(d) < 360]  # a small original: its transcode is all there is
    if below:
        return max(below, key=lambda d: (lines(d), -light(d)))["src"]
    if info.get("url") and 0 < (info.get("size") or 0) <= ORIGINAL_MAX:
        return strip_query(info["url"])
    return None


def is_commons_original(url: str) -> bool:
    return "upload.wikimedia.org" in url and "/transcoded/" not in url


def nasa_renditions(assets: list) -> list[str]:
    """From a NASA item's asset manifest, its MP4 renditions roughly smallest first (https)."""
    mp4s = [a for a in assets if isinstance(a, str) and a.lower().endswith(".mp4")]

    def rank(link):
        m = re.search(r"~([a-z]+)(?:_\d+)?\.mp4$", link, re.I)
        kind = m.group(1).lower() if m else ""
        return NASA_ORDER.index(kind) if kind in NASA_ORDER else len(NASA_ORDER)

    return [re.sub(r"^http://", "https://", link) for link in sorted(mp4s, key=rank)]


def choose_nasa(renditions: list[str], probe) -> tuple[str, dict] | None:
    """The first rendition (smallest first) with at least MIN_LINES lines, as (url, probe info);
    ``probe(url)`` gives {"height", "duration", "bit_rate"} or None."""
    for url in renditions:
        info = probe(url)
        if info and (info.get("height") or 0) >= MIN_LINES:
            return url, info
    return None


def absurd(duration: float | None, bit_rate: float | None = None) -> str | None:
    """Why a source is not worth reading (too short, implausibly long or heavy), or None."""
    if duration is not None and duration < MIN_SECONDS:
        return f"only {duration:.1f} s"
    if duration is not None and duration > MAX_HOURS * 3600:
        return f"{duration / 3600:.0f} h long"
    if duration is not None and duration > MAX_SOURCE_MINUTES * 60:  # whole films: the first minute is credits
        return f"{duration / 60:.0f} min long (a whole film)"
    if bit_rate and bit_rate > MAX_BITRATE:
        return f"{bit_rate / 1e6:.0f} Mbit/s"
    return None


def commons_entry(page: dict) -> dict | None:
    """What to fetch and catalogue for one Commons search result, or None if it does not qualify
    (with the reason in ``skip`` when it is worth logging)."""
    info = (page.get("videoinfo") or [{}])[0]
    if info.get("mediatype") not in (None, "VIDEO") or not info.get("url"):
        return None
    meta = info.get("extmetadata") or {}
    licence = plain((meta.get("LicenseShortName") or {}).get("value", ""))
    if not open_licence(licence):
        return {"skip": f"licence {licence or '?'}"}
    why = absurd(info.get("duration"))
    if why:
        return {"skip": why}
    fetch = choose_derivative(info)
    if not fetch:
        return {"skip": f"no small transcode and {(info.get('size') or 0) / 1e6:.0f} MB original"}
    author = plain((meta.get("Artist") or {}).get("value", ""))[:80]
    return {"fetch": fetch, "title": clean_title(page.get("title", "")),
            "description": plain((meta.get("ImageDescription") or {}).get("value", ""))[:400],
            "license": f"{licence}; {author}" if author else licence,
            "url": info.get("descriptionurl") or strip_query(info["url"])}


# ---------------------------------------------------------------------- ffmpeg

def ffmpeg_clip(source, out_mp4, seconds: float = SECONDS, height: int = HEIGHT) -> float:
    """The fallback for ``VideoKit.clip``: the first ``seconds`` of ``source`` (a path or https URL) as H.264
    of at most ``height`` lines in ``out_mp4``; the duration kept."""
    source = str(source)
    agent = ["-user_agent", USER_AGENT] if source.startswith("http") else []
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *agent, "-t", str(seconds),
               "-i", source, "-vf", f"scale=-2:'min({height},ih)'", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "28", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k", "-ac", "1",
               "-movflags", "+faststart", str(out_mp4)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        Path(out_mp4).unlink(missing_ok=True)
        raise RuntimeError((done.stderr or done.stdout).strip()[-300:] or f"ffmpeg exit {done.returncode}")
    return float(probe(out_mp4)["duration"])


def probe(source) -> dict | None:
    """Height, duration and bit rate of a video (path or URL), or None if ffprobe cannot read it."""
    source = str(source)
    agent = ["-user_agent", USER_AGENT] if source.startswith("http") else []
    done = subprocess.run(["ffprobe", "-v", "error", *agent, "-select_streams", "v:0", "-show_entries",
                           "stream=height,codec_name:format=duration,bit_rate", "-of", "json", source],
                          capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        return None
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return None
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}

    def number(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    return {"height": int(stream.get("height") or 0), "codec": stream.get("codec_name"),
            "duration": number(fmt.get("duration")), "bit_rate": number(fmt.get("bit_rate"))}


def make_clipper():
    """``clip(source, out, seconds, height) -> duration``: VideoKit's when it is importable and can be told
    the User-Agent for URLs, else the ffmpeg command above (always used for URLs if VideoKit cannot)."""
    try:
        from aether.perception.video import VideoKit
    except Exception:  # noqa: BLE001 (not written yet, or broken: the fallback does the same)
        return ffmpeg_clip, "ffmpeg (fallback)"
    try:
        kit = VideoKit()
    except Exception:  # noqa: BLE001
        kit = VideoKit
    try:
        accepts = set(inspect.signature(kit.clip).parameters)
    except (TypeError, ValueError):
        accepts = set()
    agent_kw = next((k for k in ("user_agent", "agent") if k in accepts), None)

    def clip(source, out_mp4, seconds=SECONDS, height=HEIGHT):
        if str(source).startswith("http") and not agent_kw:
            return ffmpeg_clip(source, out_mp4, seconds, height)  # keep our generic client name on the wire
        extra = {agent_kw: USER_AGENT} if agent_kw and str(source).startswith("http") else {}
        return float(kit.clip(source, out_mp4, seconds=seconds, height=height, **extra))

    return clip, "VideoKit" + ("" if agent_kw else " (ffmpeg fallback for URLs)")


# ---------------------------------------------------------------------- filling

def get_json(session, url: str, params: dict | None = None):
    """A JSON reply, waiting out 429/503 (Retry-After when given, else 30 s, 60 s, 90 s)."""
    for attempt in range(4):
        reply = session.get(url, params=params, headers=HEADERS, timeout=60)
        if reply.status_code in (429, 503) and attempt < 3:
            wait = reply.headers.get("Retry-After", "")
            pause = min(300.0, float(wait)) if wait.isdigit() else 30.0 * (attempt + 1)
            print(f"  {reply.status_code} from {urlsplit(url).netloc}; waiting {pause:.0f} s", flush=True)
            time.sleep(pause)
            continue
        reply.raise_for_status()
        return reply.json()
    return None


class Filler:
    def __init__(self, library: VideoLibrary, max_mb: float, seconds: float = SECONDS, clipper=None):
        self.library, self.max_mb, self.seconds = library, max_mb, seconds
        self.clip = clipper or ffmpeg_clip
        self.added = 0
        self.failed = 0

    def full(self) -> bool:
        return self.library.stats()["bytes"] >= self.max_mb * 1e6

    def add_source(self, fetch: str, **meta) -> bool:
        """Cut, encode and catalogue the first minute of ``fetch`` (a URL or path); ``meta['url']`` is where
        it is catalogued (defaults to ``fetch``)."""
        meta.setdefault("url", fetch)
        if self.library.has_url(meta["url"]):
            return False
        started = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "clip.mp4"
            for attempt in range(4):
                try:
                    duration = float(self.clip(fetch, out, seconds=self.seconds, height=HEIGHT))
                    break
                except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
                    text = str(exc)
                    if re.search(r"\b(429|503)\b", text) and attempt < 3 and not is_commons_original(fetch):
                        pause = 30.0 * (attempt + 1)
                        print(f"  busy ({text[-60:]}); waiting {pause:.0f} s", flush=True)
                        time.sleep(pause)
                        continue
                    self.failed += 1
                    print(f"  skipped {meta.get('title')!r}: {text[-200:]}", file=sys.stderr, flush=True)
                    time.sleep(PAUSE)
                    return False
            if duration < MIN_SECONDS:
                print(f"  skipped {meta.get('title')!r}: only {duration:.1f} s kept", flush=True)
                time.sleep(PAUSE)
                return False
            size = out.stat().st_size
            video_id = self.library.add(out, move=True, duration=duration, **meta)
        if video_id is not None:
            self.added += 1
            print(f"[{self.added}] {meta.get('source', '')} #{video_id} {meta.get('title', '')[:60]!r}: "
                  f"{duration:.1f} s, {size / 1e6:.1f} MB, {time.time() - started:.0f} s", flush=True)
        time.sleep(PAUSE)
        return video_id is not None


def local(filler: Filler, folder: Path) -> None:
    for path in sorted(Path(folder).rglob("*")):
        if path.suffix.lower() in (".mp4", ".mov", ".m4v", ".webm", ".ogv", ".mkv", ".avi") and not filler.full():
            filler.add_source(str(path), title=path.stem, description=path.parent.name, source="local",
                              license="local copy", url=f"file://{quote(str(path))}")


def commons(filler: Filler, count: int, session) -> None:
    """Round-robin over the topics, a few clips from each per pass, so the library is varied."""
    api = "https://commons.wikimedia.org/w/api.php"
    start = filler.added - filler.library.stats()["sources"].get("commons", 0)  # a target for the library
    per_pass = max(1, math.ceil(count / len(COMMONS_TOPICS)))
    offsets: dict[str, int | None] = {topic: 0 for topic in COMMONS_TOPICS}
    while filler.added - start < count and not filler.full() and any(v is not None for v in offsets.values()):
        for topic in COMMONS_TOPICS:
            if offsets[topic] is None:
                continue
            got = pages_read = 0
            while got < per_pass and offsets[topic] is not None and pages_read < 3:
                pages_read += 1
                params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
                          "gsrsearch": f"filetype:video {topic}", "gsrlimit": 20, "gsroffset": offsets[topic],
                          "prop": "videoinfo", "viprop": "url|size|mime|mediatype|extmetadata|derivatives",
                          "viextmetadatalanguage": "en"}
                try:
                    data = get_json(session, api, params) or {}
                except Exception as exc:  # noqa: BLE001 (network or JSON: move on to the next topic)
                    print(f"  commons search {topic!r} failed: {exc}", file=sys.stderr, flush=True)
                    offsets[topic] = None
                    break
                pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
                offsets[topic] = (data.get("continue") or {}).get("gsroffset")
                for page in pages:
                    entry = commons_entry(page)
                    if not entry or "skip" in entry or filler.library.has_url(entry["url"]):
                        continue
                    fetch = entry.pop("fetch")
                    if filler.add_source(fetch, source="commons", **entry):
                        got += 1
                    if got >= per_pass or filler.added - start >= count or filler.full():
                        break
                if filler.added - start >= count or filler.full():
                    return
                time.sleep(PAUSE)


def nasa(filler: Filler, count: int, session) -> None:
    start = filler.added - filler.library.stats()["sources"].get("nasa", 0)  # a target for the library
    if filler.added - start >= count:
        return
    per_query = max(1, math.ceil(count / len(NASA_QUERIES)))
    for _ in range(3):  # passes: a few per query each time round, so it is varied
        for query in NASA_QUERIES:
            got = 0
            for page in range(1, 6):
                if got >= per_query:
                    break
                try:
                    data = get_json(session, "https://images-api.nasa.gov/search",
                                    {"q": query, "media_type": "video", "page": page, "page_size": 25}) or {}
                except Exception as exc:  # noqa: BLE001
                    print(f"  nasa search {query!r} failed: {exc}", file=sys.stderr, flush=True)
                    break
                items = data.get("collection", {}).get("items", [])
                if not items:
                    break
                for item in items:
                    meta = (item.get("data") or [{}])[0]
                    nasa_id = meta.get("nasa_id", "")
                    url = f"https://images.nasa.gov/details/{quote(nasa_id)}" if nasa_id else ""
                    if not url or not item.get("href") or filler.library.has_url(url):
                        continue
                    try:
                        assets = get_json(session, item["href"].replace(" ", "%20"))
                    except Exception:  # noqa: BLE001
                        continue
                    chosen = choose_nasa(nasa_renditions(assets if isinstance(assets, list) else []), probe)
                    if not chosen:
                        continue
                    fetch, info = chosen
                    why = absurd(info.get("duration"), info.get("bit_rate"))
                    if why:
                        print(f"  passed over {meta.get('title', nasa_id)!r}: {why}", flush=True)
                        continue
                    if filler.add_source(fetch.replace(" ", "%20"), title=(meta.get("title") or nasa_id)[:200],
                                         description=plain(meta.get("description", ""))[:400], source="nasa",
                                         license="Public domain (NASA)", url=url):
                        got += 1
                    if filler.added - start >= count or filler.full():
                        return
                    if got >= per_query:
                        break
                time.sleep(PAUSE)
        if filler.added - start >= count or filler.full():
            return


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local", type=Path, help="cut clips from a local folder of videos (no network)")
    parser.add_argument("--commons", type=int, default=220)
    parser.add_argument("--nasa", type=int, default=80)
    parser.add_argument("--max-mb", type=float, default=1200.0)
    parser.add_argument("--seconds", type=float, default=SECONDS, help="keep this much of each clip")
    parser.add_argument("--root", type=Path, default=DEFAULT_DIR)
    args = parser.parse_args()
    library = VideoLibrary(args.root)
    clipper, how = make_clipper()
    print(f"video library {args.root} ({library.stats()['videos']} clips); encoding with {how}", flush=True)
    filler = Filler(library, args.max_mb, args.seconds, clipper)
    started = time.time()
    if args.local:
        local(filler, args.local)  # --local alone never touches the network
    else:
        import requests
        session = requests.Session()
        if args.commons:
            commons(filler, args.commons, session)
        if args.nasa and not filler.full():
            nasa(filler, args.nasa, session)
    print(f"added {filler.added} ({filler.failed} failed) in {time.time() - started:.0f} s; "
          f"library now {library.stats()}", flush=True)
    library.close()


if __name__ == "__main__":
    main()
