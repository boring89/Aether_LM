"""The image library (M28): a few thousand open pictures, kept small (768 px), with titles and descriptions.

A folder of PNG/JPEG files and an SQLite catalogue next to it. Filled by ``scripts/fetch_images.py`` from
open sources (Wikimedia Commons, NASA, the Met's open access) or by ``add`` from local files; Aether
only reads it. The catalogue also keeps what Aether's reflex layer made of a picture it has looked at:
its feature print, to tell the familiar from the new.
"""

from __future__ import annotations

import json
import math
import random
import shutil
import sqlite3
import threading
import zlib
import time
from pathlib import Path
from ..dbutil import close_when_idle

SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY,
    file TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    width INTEGER, height INTEGER,
    added REAL NOT NULL,
    looked REAL,
    print TEXT
);
"""


class ImageLibrary:
    def __init__(self, root: Path, readonly: bool = False):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(self.root / "catalogue.db"), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.readonly = readonly

    def close(self) -> None:
        # 12-13: never under a query another thread is still running (see dbutil.close_when_idle)
        close_when_idle(self.conn, self._lock)

    # ------------------------------------------------------------------ filling (the builder, not Aether)

    def add(self, source_file: Path, title: str, description: str = "", source: str = "", license: str = "",
            url: str = "", shrink=None) -> int | None:
        """Copy a picture in (``shrink(src, dst)`` scales it down, e.g. ``VisionKit.crop``); its id, or
        None if it is already there."""
        source_file = Path(source_file)
        name = f"{int(time.time() * 1000)}-{zlib.crc32((title + url).encode()) % 10 ** 8}.jpg"  # ~70 KB at 768 px
        target = self.root / name
        if shrink is not None:
            shrink(source_file, target)
        else:
            target = target.with_suffix(source_file.suffix.lower() or ".jpg")
            shutil.copyfile(source_file, target)
        with self._lock:
            if url and self.conn.execute("SELECT 1 FROM images WHERE url = ?", (url,)).fetchone():
                target.unlink(missing_ok=True)
                return None
            cursor = self.conn.execute(
                "INSERT INTO images (file, title, description, source, license, url, added) VALUES (?,?,?,?,?,?,?)",
                (target.name, title[:300], description[:2000], source[:80], license[:120], url[:500], time.time()))
            self.conn.commit()
            return cursor.lastrowid

    # ------------------------------------------------------------------ reading (Aether)

    def _entry(self, row) -> dict:
        return {"id": row["id"], "title": row["title"], "description": row["description"], "source": row["source"],
                "license": row["license"], "path": str(self.root / row["file"]), "looked": row["looked"]}

    def get(self, image_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM images WHERE id = ?", (int(image_id),)).fetchone()
        return self._entry(row) if row else None

    def pick(self, rng: random.Random | None = None, query: str = "") -> dict | None:
        """A picture not looked at yet: matching ``query`` in title or description if any does, else any."""
        rng = rng or random.Random()
        with self._lock:
            rows = []
            if query:
                like = f"%{query}%"
                rows = self.conn.execute("SELECT * FROM images WHERE looked IS NULL AND (title LIKE ? OR description "
                                         "LIKE ?) LIMIT 200", (like, like)).fetchall()
            if not rows:
                count = self.conn.execute("SELECT COUNT(*) FROM images WHERE looked IS NULL").fetchone()[0]
                if not count:
                    return None
                rows = self.conn.execute("SELECT * FROM images WHERE looked IS NULL LIMIT 1 OFFSET ?",
                                         (rng.randrange(count),)).fetchall()
        return self._entry(rng.choice(rows)) if rows else None

    def mark_looked(self, image_id: int, featureprint: list[float] | None) -> None:
        with self._lock:
            self.conn.execute("UPDATE images SET looked = ?, print = ? WHERE id = ?",
                              (time.time(), json.dumps([round(v, 4) for v in featureprint or []]), int(image_id)))
            self.conn.commit()

    def novelty(self, featureprint: list[float], exclude: int | None = None) -> float:
        """How unlike anything looked at before (0 familiar .. 1 new): the distance to the nearest feature
        print, over a typical distance between unrelated pictures."""
        if not featureprint:
            return 0.5
        with self._lock:
            prints = [json.loads(row[0]) for row in self.conn.execute(
                "SELECT print FROM images WHERE print IS NOT NULL AND print != '[]' AND id != ?", (exclude or -1,))]
        if not prints:
            return 1.0
        nearest = min((math.dist(featureprint, other) for other in prints if len(other) == len(featureprint)),
                      default=self.unrelated)
        return round(min(1.0, max(0.0, (nearest - self.alike) / (self.unrelated - self.alike))), 3)

    # Distances between Vision's feature prints, measured on macOS's built-in pictures (12-09): two flowers
    # 0.6, unrelated things (a medal, a piano) 1.1 to 1.2.
    alike, unrelated = 0.55, 1.1

    def stats(self) -> dict:
        with self._lock:
            total, looked = self.conn.execute("SELECT COUNT(*), COUNT(looked) FROM images").fetchone()
            sources = dict(self.conn.execute("SELECT source, COUNT(*) FROM images GROUP BY source").fetchall())
        size = sum(p.stat().st_size for p in self.root.iterdir() if p.is_file())
        return {"images": total, "looked": looked, "sources": sources, "mb": round(size / 1e6, 1)}
