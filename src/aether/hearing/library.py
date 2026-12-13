"""The sound library (M31): about a thousand open recordings, 30 s each, with titles and descriptions.

The counterpart of the image library: a folder of short AAC (.m4a) files and an SQLite catalogue next to
it. Filled by ``scripts/fetch_sounds.py`` from open sources (Wikimedia Commons, NASA) or by ``add`` from
local files; Aether only reads it. The catalogue also keeps what Aether's reflex layer made of a sound it
has heard: its label vector ({label: confidence} from macOS's sound classifier), to tell the familiar
from the new.
"""

from __future__ import annotations

import json
import math
import random
import shutil
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from ..dbutil import close_when_idle

SCHEMA = """
CREATE TABLE IF NOT EXISTS sounds (
    id INTEGER PRIMARY KEY,
    file TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    duration REAL,
    added REAL NOT NULL,
    heard REAL,
    vector TEXT
);
"""


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    """Cosine similarity of two sparse label vectors (labels missing from one count as 0)."""
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


class SoundLibrary:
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

    def has_url(self, url: str) -> bool:
        with self._lock:
            return bool(url) and self.conn.execute("SELECT 1 FROM sounds WHERE url = ?", (url,)).fetchone() is not None

    def add(self, source_file: Path, title: str, description: str = "", source: str = "", license: str = "",
            url: str = "", duration: float | None = None, convert=None) -> int | None:
        """Copy a sound in (``convert(src, dst)`` cuts and encodes it to ``dst``, an .m4a, and may return
        its duration); its id, or None if it is already there (by URL)."""
        source_file = Path(source_file)
        if self.has_url(url):
            return None
        name = f"{int(time.time() * 1000)}-{zlib.crc32((title + url).encode()) % 10 ** 8}.m4a"  # ~240 KB for 30 s
        target = self.root / name
        if convert is not None:
            measured = convert(source_file, target)
            if duration is None and isinstance(measured, (int, float)):
                duration = float(measured)
        else:
            target = target.with_suffix(source_file.suffix.lower() or ".m4a")
            shutil.copyfile(source_file, target)
        with self._lock:
            if url and self.conn.execute("SELECT 1 FROM sounds WHERE url = ?", (url,)).fetchone():
                target.unlink(missing_ok=True)
                return None
            cursor = self.conn.execute(
                "INSERT INTO sounds (file, title, description, source, license, url, duration, added) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (target.name, title[:300], description[:2000], source[:80], license[:200], url[:500],
                 round(duration, 2) if duration is not None else None, time.time()))
            self.conn.commit()
            return cursor.lastrowid

    # ------------------------------------------------------------------ reading (Aether)

    def _entry(self, row) -> dict:
        return {"id": row["id"], "title": row["title"], "description": row["description"], "source": row["source"],
                "license": row["license"], "path": str(self.root / row["file"]), "duration": row["duration"],
                "heard": row["heard"]}

    def get(self, sound_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM sounds WHERE id = ?", (int(sound_id),)).fetchone()
        return self._entry(row) if row else None

    def pick(self, rng: random.Random | None = None, query: str = "") -> dict | None:
        """A sound not heard yet: matching ``query`` in title or description if any does, else any."""
        rng = rng or random.Random()
        with self._lock:
            rows = []
            if query:
                like = f"%{query}%"
                rows = self.conn.execute("SELECT * FROM sounds WHERE heard IS NULL AND (title LIKE ? OR description "
                                         "LIKE ?) LIMIT 200", (like, like)).fetchall()
            if not rows:
                count = self.conn.execute("SELECT COUNT(*) FROM sounds WHERE heard IS NULL").fetchone()[0]
                if not count:
                    return None
                rows = self.conn.execute("SELECT * FROM sounds WHERE heard IS NULL LIMIT 1 OFFSET ?",
                                         (rng.randrange(count),)).fetchall()
        return self._entry(rng.choice(rows)) if rows else None

    def mark_heard(self, sound_id: int, vector: dict[str, float] | None) -> None:
        with self._lock:
            self.conn.execute("UPDATE sounds SET heard = ?, vector = ? WHERE id = ?",
                              (time.time(), json.dumps({k: round(v, 3) for k, v in (vector or {}).items()}),
                               int(sound_id)))
            self.conn.commit()

    def novelty(self, vector: dict[str, float], exclude: int | None = None) -> float:
        """How unlike anything heard before (0 familiar .. 1 new): one minus the cosine similarity to the
        nearest label vector, between a distance that means "the same kind of sound" and one that means
        "unrelated"."""
        if not vector:
            return 0.5
        with self._lock:
            vectors = [json.loads(row[0]) for row in self.conn.execute(
                "SELECT vector FROM sounds WHERE vector IS NOT NULL AND vector != '{}' AND id != ?",
                (exclude or -1,))]
        if not vectors:
            return 1.0
        nearest = 1.0 - max(cosine(vector, other) for other in vectors)
        return round(min(1.0, max(0.0, (nearest - self.alike) / (self.unrelated - self.alike))), 3)

    # Cosine distances between label vectors, measured on macOS's built-in alert sounds and synthesised tones
    # (12-11): two pings (Ping, Tink) or two soft synth notes 0.11 to 0.13; a typical pair of unlike alerts
    # 0.4; a ping against a breath (Tink, Blow) 0.93. Every one of them is partly "music", which keeps
    # unrelated sounds from reaching 1, so 0.7 already counts as wholly new. Worth measuring again on the
    # real library (birds against orchestras against speech) once it is in.
    alike, unrelated = 0.1, 0.7

    def stats(self) -> dict:
        with self._lock:
            total, heard = self.conn.execute("SELECT COUNT(*), COUNT(heard) FROM sounds").fetchone()
            seconds = self.conn.execute("SELECT COALESCE(SUM(duration), 0) FROM sounds").fetchone()[0]
            sources = dict(self.conn.execute("SELECT source, COUNT(*) FROM sounds GROUP BY source").fetchall())
        size = sum(p.stat().st_size for p in self.root.iterdir() if p.is_file())
        return {"sounds": total, "heard": heard, "minutes": round(seconds / 60, 1), "sources": sources,
                "mb": round(size / 1e6, 1)}
