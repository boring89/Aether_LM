"""Long-term memory records with keyword retrieval (M2).

Records carry the fields from spec §70 (importance, timestamp, access_count).
Retrieval is lexical: Latin words plus CJK character bigrams, weighted by
inverse document frequency, so Chinese works without a segmenter. Vector
search replaces the scorer in M12; the interface stays the same.
"""

from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path


_WORD = re.compile(r"[a-z]+|\d+(?:\.\d+)*")
_CJK = re.compile(r"[㐀-鿿豈-﫿]+")


def tokenize(text: str) -> list[str]:
    tokens = [t for t in _WORD.findall(text.lower()) if len(t) >= 2 or t.isdigit()]
    for run in _CJK.findall(text):
        if len(run) == 1:
            tokens.append(run)
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


@dataclass
class MemoryRecord:
    id: int
    text: str
    kind: str
    source: str
    importance: float
    created: float
    access_count: int = 0
    score: float = 0.0

    def as_dict(self) -> dict:
        data = asdict(self)
        data["score"] = round(self.score, 3)
        return data


class MemoryStore:
    """SQLite-backed records; ``path=":memory:"`` for tests. Thread-safe."""

    def __init__(self, path: str | Path | None = None):
        if path is None:
            from aether.config.settings import MEMORY_DB
            path = MEMORY_DB

        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                importance REAL NOT NULL,
                created REAL NOT NULL,
                access_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self.conn.commit()

        self._records: dict[int, MemoryRecord] = {}
        self._tokens: dict[int, Counter] = {}
        self._df: Counter = Counter()
        for row in self.conn.execute("SELECT id, text, kind, source, importance, created, access_count FROM memories"):
            self._index(MemoryRecord(*row))

    def _index(self, record: MemoryRecord) -> None:
        counts = Counter(tokenize(record.text))
        self._records[record.id] = record
        self._tokens[record.id] = counts
        self._df.update(counts.keys())

    def __len__(self) -> int:
        return len(self._records)

    def store(self, text: str, kind: str = "note", source: str = "", importance: float = 0.5) -> MemoryRecord:
        with self._lock:
            created = time.time()
            cursor = self.conn.execute(
                "INSERT INTO memories (text, kind, source, importance, created) VALUES (?, ?, ?, ?, ?)",
                (text, kind, source, importance, created),
            )
            self.conn.commit()
            record = MemoryRecord(cursor.lastrowid, text, kind, source, importance, created)
            self._index(record)
            return record

    def search(self, query: str, limit: int = 5, min_score: float = 0.5) -> list[MemoryRecord]:
        """Best matches for ``query``: the sum of the IDF of matched tokens, scaled by importance."""

        with self._lock:
            query_tokens = set(tokenize(query))
            if not query_tokens or not self._records:
                return []

            total = len(self._records)
            # Tokens no record contains cannot match; they do not count against a record.
            weight = {t: math.log(1 + total / self._df[t]) for t in query_tokens if self._df[t]}

            scored = []
            for record_id, counts in self._tokens.items():
                matched = sum(w for t, w in weight.items() if t in counts)
                if matched == 0:
                    continue
                record = self._records[record_id]
                score = matched * (0.75 + 0.5 * record.importance)
                if score >= min_score:
                    scored.append((score, record.created, record))

            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            hits = []
            for score, _, record in scored[:limit]:
                record.access_count += 1
                record.score = score
                hits.append(record)

            if hits:
                self.conn.executemany(
                    "UPDATE memories SET access_count = ? WHERE id = ?",
                    [(r.access_count, r.id) for r in hits],
                )
                self.conn.commit()
            return hits

    def recent(self, limit: int = 10) -> list[MemoryRecord]:
        with self._lock:
            return sorted(self._records.values(), key=lambda r: r.created, reverse=True)[:limit]

    def close(self) -> None:
        self.conn.close()
