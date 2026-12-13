"""The video library (M35): a few hundred open clips, at most a minute each at 480p, with titles and descriptions.

The counterpart of the image and sound libraries: a folder of short H.264 (.mp4) files and an SQLite
catalogue (``videos.db``) next to them. Filled by ``scripts/fetch_videos.py`` from open sources
(Wikimedia Commons, NASA) or by ``add`` from local files; Aether only reads it. The catalogue also keeps
what Aether made of a clip it has watched: a short note and its labels.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from ..dbutil import close_when_idle

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY,
    file TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    url TEXT UNIQUE,
    duration REAL,
    added REAL NOT NULL,
    watched REAL,
    note TEXT,
    labels TEXT
);
"""


class VideoLibrary:
    def __init__(self, root: Path, readonly: bool = False):
        self.root = Path(root)
        self.readonly = readonly
        self._lock = threading.Lock()
        if readonly:
            # Aether's side: never creates or changes anything (mark_watched is the one write it makes).
            self.conn = sqlite3.connect(str(self.root / "videos.db"), check_same_thread=False) \
                if (self.root / "videos.db").exists() else sqlite3.connect(":memory:", check_same_thread=False)
        else:
            self.root.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(self.root / "videos.db"), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        # 12-13: never under a query another thread is still running (see dbutil.close_when_idle)
        close_when_idle(self.conn, self._lock)

    # ------------------------------------------------------------------ filling (the builder, not Aether)

    def has_url(self, url: str) -> bool:
        with self._lock:
            return bool(url) and self.conn.execute("SELECT 1 FROM videos WHERE url = ?", (url,)).fetchone() is not None

    def add(self, source_file: Path, title: str, description: str = "", source: str = "", license: str = "",
            url: str = "", duration: float = 0.0, move: bool = False) -> int | None:
        """Bring a clip in (copied, or moved with ``move``) under a generated name keeping its suffix; its id,
        or None if a clip with this URL is already there."""
        if self.readonly:
            raise PermissionError("the video library is open read-only")
        source_file = Path(source_file)
        if self.has_url(url):
            return None
        stem = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "clip"
        suffix = re.sub(r"[^a-z0-9.]", "", source_file.suffix.lower()) or ".mp4"
        target = self.root / f"{int(time.time() * 1000)}-{zlib.crc32((title + url).encode()) % 10 ** 8}-{stem}{suffix}"
        if move:
            shutil.move(str(source_file), target)
        else:
            shutil.copyfile(source_file, target)
        with self._lock:
            if url and self.conn.execute("SELECT 1 FROM videos WHERE url = ?", (url,)).fetchone():
                target.unlink(missing_ok=True)
                return None
            cursor = self.conn.execute(
                "INSERT INTO videos (file, title, description, source, license, url, duration, added) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (target.name, title[:300], description[:2000], source[:80], license[:200], url[:500] or None,
                 round(float(duration or 0.0), 2), time.time()))
            self.conn.commit()
            return cursor.lastrowid

    # ------------------------------------------------------------------ reading (Aether)

    def _entry(self, row) -> dict:
        return {"id": row["id"], "title": row["title"], "description": row["description"], "source": row["source"],
                "license": row["license"], "url": row["url"] or "", "path": str((self.root / row["file"]).resolve()),
                "duration": row["duration"], "watched": row["watched"], "note": row["note"],
                "labels": json.loads(row["labels"]) if row["labels"] else None}

    def get(self, video_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM videos WHERE id = ?", (int(video_id),)).fetchone()
        return self._entry(row) if row else None

    def pick(self, rng: random.Random | None = None, query: str = "") -> dict | None:
        """A clip not watched yet: matching ``query`` in title or description if any does, else any."""
        rng = rng or random.Random()
        with self._lock:
            rows = []
            if query:
                like = f"%{query}%"
                rows = self.conn.execute("SELECT * FROM videos WHERE watched IS NULL AND (title LIKE ? OR "
                                         "description LIKE ?) LIMIT 200", (like, like)).fetchall()
            if not rows:
                count = self.conn.execute("SELECT COUNT(*) FROM videos WHERE watched IS NULL").fetchone()[0]
                if not count:
                    return None
                rows = self.conn.execute("SELECT * FROM videos WHERE watched IS NULL LIMIT 1 OFFSET ?",
                                         (rng.randrange(count),)).fetchall()
        return self._entry(rng.choice(rows)) if rows else None

    def mark_watched(self, video_id: int, note: str = "", labels=None) -> None:
        """Record that a clip was watched, with what Aether made of it (``labels``: a list or a dict)."""
        with self._lock:
            self.conn.execute("UPDATE videos SET watched = ?, note = ?, labels = ? WHERE id = ?",
                              (time.time(), (note or "")[:2000],
                               json.dumps(labels) if labels is not None else None, int(video_id)))
            self.conn.commit()

    def stats(self) -> dict:
        with self._lock:
            total, watched = self.conn.execute("SELECT COUNT(*), COUNT(watched) FROM videos").fetchone()
            seconds = self.conn.execute("SELECT COALESCE(SUM(duration), 0) FROM videos").fetchone()[0]
            sources = dict(self.conn.execute("SELECT source, COUNT(*) FROM videos GROUP BY source").fetchall())
            files = [row[0] for row in self.conn.execute("SELECT file FROM videos")]
        size = sum((self.root / f).stat().st_size for f in files if (self.root / f).is_file())
        return {"videos": total, "watched": watched, "seconds": round(float(seconds), 1), "bytes": size,
                "sources": sources}
