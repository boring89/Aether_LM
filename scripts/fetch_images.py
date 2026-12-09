#!/usr/bin/env python3
"""Fill Aether's image library (M28). Written 12-09; NOT run yet: it downloads, so it waits for the user.

    .venv/bin/python scripts/fetch_images.py --local "/Library/User Pictures"      # no network: copies
    .venv/bin/python scripts/fetch_images.py --commons 3000 --nasa 1000 --met 1000  # the agreed ~5000

Every picture is scaled to at most 768 px (PNG) with the on-device helper, so the whole library stays near
0.5 GB (``--max-mb`` stops it, default 800). Sources are open: Wikimedia Commons featured and quality
pictures (CC BY / CC BY-SA / public domain; the licence and author are kept), NASA's image library
(public domain), the Met's open access (CC0). The requests carry a generic client name and nothing about
the user. Already-fetched pictures (by URL) are skipped, so it can be stopped and run again.
"""

from __future__ import annotations

import argparse
import html
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aether.config import settings  # noqa: E402
from aether.perception.vision import PerceptionError, VisionKit  # noqa: E402
from aether.sight.library import ImageLibrary  # noqa: E402

HEADERS = {"User-Agent": "AetherLM-image-library/0.1 (offline learning library; small batches)"}
PAUSE = 1.0  # seconds between requests, to be gentle


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


class Filler:
    def __init__(self, library: ImageLibrary, kit: VisionKit, max_mb: float):
        self.library, self.kit, self.max_mb = library, kit, max_mb
        self.added = 0

    def full(self) -> bool:
        return self.library.stats()["mb"] >= self.max_mb

    def shrink(self, source: Path, target: Path) -> None:
        self.kit.crop(source, target, (0, 0, 1, 1), max_side=768)

    def add_file(self, path: Path, **meta) -> None:
        try:
            if self.library.add(path, shrink=self.shrink, **meta) is not None:
                self.added += 1
        except PerceptionError as exc:
            print(f"  skipped {meta.get('title')}: {exc}", file=sys.stderr)

    def add_url(self, url: str, session, **meta) -> None:
        import requests
        with tempfile.TemporaryDirectory() as tmp:
            try:
                reply = session.get(url, headers=HEADERS, timeout=60)
                reply.raise_for_status()
            except requests.RequestException as exc:
                print(f"  failed {url}: {exc}", file=sys.stderr)
                return
            suffix = Path(url.split("?")[0]).suffix.lower() or ".jpg"
            path = Path(tmp) / f"image{suffix}"
            path.write_bytes(reply.content)
            self.add_file(path, url=url, **meta)
        time.sleep(PAUSE)


def local(filler: Filler, folder: Path) -> None:
    for path in sorted(folder.rglob("*")):
        if path.suffix.lower() in (".jpg", ".jpeg", ".png", ".heic", ".tif", ".tiff") and not filler.full():
            filler.add_file(path, title=path.stem, description=f"{path.parent.name}", source="local",
                            license="local copy", url=f"file://{path}")


def commons(filler: Filler, count: int, session) -> None:
    api = "https://commons.wikimedia.org/w/api.php"
    for category in ("Featured_pictures_on_Wikimedia_Commons", "Quality_images"):
        cont: dict = {}
        while filler.added < count and not filler.full():
            params = {"action": "query", "format": "json", "generator": "categorymembers", "gcmtype": "file",
                      "gcmtitle": f"Category:{category}", "gcmlimit": 50, "prop": "imageinfo",
                      "iiprop": "url|extmetadata", "iiurlwidth": 768, **cont}
            data = session.get(api, params=params, headers=HEADERS, timeout=60).json()
            for page in (data.get("query") or {}).get("pages", {}).values():
                info = (page.get("imageinfo") or [{}])[0]
                meta = info.get("extmetadata") or {}
                licence = plain((meta.get("LicenseShortName") or {}).get("value", ""))
                if not info.get("thumburl") or not re.search(r"CC|Public domain|PD", licence, re.I):
                    continue
                filler.add_url(info["thumburl"], session, title=page["title"].removeprefix("File:").rsplit(".", 1)[0],
                               description=plain((meta.get("ImageDescription") or {}).get("value", ""))[:1500],
                               source="commons",
                               license=f"{licence}; {plain((meta.get('Artist') or {}).get('value', ''))[:80]}")
                if filler.added >= count or filler.full():
                    return
            if "continue" not in data:
                break
            cont = data["continue"]
            time.sleep(PAUSE)


def nasa(filler: Filler, count: int, session) -> None:
    start = filler.added
    for query in ("nebula", "galaxy", "earth from space", "mars surface", "astronaut", "saturn", "aurora",
                  "hurricane", "moon", "telescope"):
        for page in range(1, 6):
            data = session.get("https://images-api.nasa.gov/search", params={"q": query, "media_type": "image",
                                                                             "page": page}, headers=HEADERS,
                               timeout=60).json()
            for item in data.get("collection", {}).get("items", []):
                meta, links = (item.get("data") or [{}])[0], item.get("links") or []
                url = next((l["href"] for l in links if l.get("rel") == "preview"), None)
                if url:
                    filler.add_url(url, session, title=meta.get("title", "NASA image")[:200],
                                   description=plain(meta.get("description", ""))[:1500], source="nasa",
                                   license="public domain (NASA)")
                if filler.added - start >= count or filler.full():
                    return
            time.sleep(PAUSE)


def met(filler: Filler, count: int, session) -> None:
    start = filler.added
    base = "https://collectionapi.metmuseum.org/public/collection/v1"
    for query in ("landscape", "flowers", "animal", "portrait", "ship", "city", "mountain", "bird", "sea", "tree"):
        found = session.get(f"{base}/search", params={"q": query, "hasImages": "true", "isPublicDomain": "true"},
                            headers=HEADERS, timeout=60).json()
        for object_id in (found.get("objectIDs") or [])[:150]:
            obj = session.get(f"{base}/objects/{object_id}", headers=HEADERS, timeout=60).json()
            url = obj.get("primaryImageSmall")
            if url and obj.get("isPublicDomain"):
                who = obj.get("artistDisplayName") or obj.get("culture") or ""
                filler.add_url(url, session, title=obj.get("title", "untitled")[:200],
                               description=", ".join(x for x in (who, obj.get("objectDate"), obj.get("medium"),
                                                                 obj.get("department")) if x)[:1500],
                               source="met", license="CC0 (The Met open access)")
            if filler.added - start >= count or filler.full():
                return
            time.sleep(PAUSE)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local", type=Path, help="copy pictures from a local folder (no network)")
    parser.add_argument("--commons", type=int, default=0)
    parser.add_argument("--nasa", type=int, default=0)
    parser.add_argument("--met", type=int, default=0)
    parser.add_argument("--max-mb", type=float, default=800.0)
    parser.add_argument("--into", type=Path, default=settings.IMAGES_DIR)
    args = parser.parse_args()
    library = ImageLibrary(args.into)
    filler = Filler(library, VisionKit(timeout=120), args.max_mb)
    if args.local:
        local(filler, args.local)
    if args.commons or args.nasa or args.met:
        import requests
        session = requests.Session()
        if args.commons:
            commons(filler, args.commons, session)
        if args.nasa:
            nasa(filler, args.nasa, session)
        if args.met:
            met(filler, args.met, session)
    print(f"added {filler.added}; library now {library.stats()}")
    library.close()


if __name__ == "__main__":
    main()
