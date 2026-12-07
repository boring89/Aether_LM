"""Change journal for workspace files: every write or delete can be rolled back (M3)."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class JournalEntry:
    id: int
    time: float
    op: str              # write | delete | rollback
    path: str
    existed: bool        # did the file exist before the change?
    requester: str = ""
    rolled_back: bool = False
    note: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


class Journal:
    """Keeps the previous content of each changed file. ``path=None`` keeps it in memory."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else None
        self._lock = threading.Lock()
        self._entries: dict[int, JournalEntry] = {}
        self._blobs: dict[int, bytes] = {}

        if self.path is not None:
            (self.path / "blobs").mkdir(parents=True, exist_ok=True)
            index = self.path / "journal.jsonl"
            if index.is_file():
                for line in index.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        entry = JournalEntry(**json.loads(line))
                        self._entries[entry.id] = entry  # later lines update earlier ones

    def record(self, op: str, path: str, previous: bytes | None, requester: str = "", note: str = "") -> JournalEntry:
        with self._lock:
            entry = JournalEntry(max(self._entries, default=0) + 1, time.time(), op, path,
                                 previous is not None, requester, note=note)
            if previous is not None:
                if self.path is None:
                    self._blobs[entry.id] = previous
                else:
                    (self.path / "blobs" / str(entry.id)).write_bytes(previous)
            self._entries[entry.id] = entry
            self._append(entry)
            return entry

    def previous(self, entry_id: int) -> bytes | None:
        entry = self._entries.get(entry_id)
        if entry is None or not entry.existed:
            return None
        if self.path is None:
            return self._blobs[entry_id]
        return (self.path / "blobs" / str(entry_id)).read_bytes()

    def get(self, entry_id: int) -> JournalEntry | None:
        return self._entries.get(entry_id)

    def mark_rolled_back(self, entry_id: int) -> None:
        with self._lock:
            entry = self._entries[entry_id]
            entry.rolled_back = True
            self._append(entry)

    def recent(self, limit: int = 20) -> list[JournalEntry]:
        with self._lock:
            return sorted(self._entries.values(), key=lambda e: e.id, reverse=True)[:limit]

    def _append(self, entry: JournalEntry) -> None:
        if self.path is None:
            return
        with (self.path / "journal.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry.as_dict(), ensure_ascii=False) + "\n")
