"""Append-only, hash-chained audit log (M3).

Each entry carries the hash of the previous one, so editing, deleting or
reordering a line is detectable with ``verify()``. The file lives outside the
workspace; no capability can reach it.

M18: a long life makes a long log. Past ``max_bytes`` the file is rotated
into a gzip segment (``audit.<first>-<last>.jsonl.gz``) and the chain simply
continues in a fresh file, so ``verify()`` still checks every entry ever
written, across all segments.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


def _digest(entry: dict) -> str:
    body = json.dumps({k: v for k, v in entry.items() if k != "hash"},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class AuditLog:
    """``path=None`` keeps entries in memory only (tests)."""

    def __init__(self, path: str | Path | None = None, max_bytes: int = 32 * 2**20):
        self.path = Path(path) if path is not None else None
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._entries: list[dict] = []
        self._seq = 0
        self._prev = GENESIS

        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            last = None
            if self.path.is_file():
                with self.path.open(encoding="utf-8") as fh:
                    for line in fh:
                        if line.strip():
                            last = line
            if last is None and self._segments():  # just rotated: the chain continues from the last segment
                with gzip.open(self._segments()[-1], "rt", encoding="utf-8") as fh:
                    for line in fh:
                        if line.strip():
                            last = line
            if last is not None:
                try:
                    entry = json.loads(last)
                    self._seq, self._prev = int(entry["seq"]), entry["hash"]
                except (ValueError, KeyError):
                    # A damaged tail is kept as evidence; verify() reports it.
                    self._prev = "damaged"

    def record(self, kind: str, **fields: Any) -> dict:
        with self._lock:
            self._seq += 1
            entry = {"seq": self._seq, "time": time.time(), "kind": kind, **fields, "prev": self._prev}
            entry["hash"] = _digest(entry)
            self._prev = entry["hash"]
            if self.path is not None:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
                    size = fh.tell()
                if size > self.max_bytes:
                    self._rotate()
            else:
                self._entries.append(entry)
            return entry

    def _segments(self) -> list[Path]:
        if self.path is None:
            return []
        pattern = re.compile(re.escape(self.path.stem) + r"\.(\d+)-(\d+)\.jsonl\.gz$")
        found = [(int(m.group(1)), p) for p in self.path.parent.glob(f"{self.path.stem}.*.jsonl.gz")
                 if (m := pattern.match(p.name))]
        return [p for _, p in sorted(found)]

    def _rotate(self) -> None:
        first = None
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    first = json.loads(line)["seq"]
                    break
        target = self.path.with_name(f"{self.path.stem}.{first}-{self._seq}.jsonl.gz")
        with self.path.open("rb") as src, gzip.open(target, "wb") as dst:
            dst.write(src.read())
        self.path.unlink()

    def entries(self, limit: int | None = None) -> list[dict]:
        with self._lock:
            if self.path is None:
                entries = list(self._entries)
            else:
                entries = []
                if self.path.is_file():
                    with self.path.open(encoding="utf-8") as fh:
                        entries = [json.loads(line) for line in fh if line.strip()]
                for segment in reversed(self._segments()):  # older entries only when asked for
                    if limit is not None and len(entries) >= limit:
                        break
                    with gzip.open(segment, "rt", encoding="utf-8") as fh:
                        entries = [json.loads(line) for line in fh if line.strip()] + entries
        return entries if limit is None else entries[-limit:]

    def verify(self) -> tuple[bool, str]:
        """Check the whole chain. Returns (ok, description of the first problem)."""

        prev, seq = GENESIS, 0
        try:
            entries = self.entries()
        except ValueError as exc:
            return False, f"unreadable line: {exc}"
        for entry in entries:
            seq += 1
            if entry.get("seq") != seq:
                return False, f"entry {seq}: sequence is {entry.get('seq')} (line missing or reordered)"
            if entry.get("prev") != prev:
                return False, f"entry {seq}: chain broken (previous entry changed or removed)"
            if _digest(entry) != entry.get("hash"):
                return False, f"entry {seq}: content was modified"
            prev = entry["hash"]
        return True, f"{seq} entries intact"
