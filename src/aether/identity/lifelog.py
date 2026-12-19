"""Aether's life log (M14): an append-only, hash-chained, signed history.

Each line of ``lifelog.jsonl`` is one entry:
``{seq, time, kind, data, prev, hash, signature}``. ``hash`` covers every
other field; ``prev`` is the previous entry's hash; ``signature`` is
Ed25519 over the hash. The first entry (``genesis``) carries the public
key, so the log proves itself: anyone holding it can check that every
entry was written, in order and unaltered, by the holder of that key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from pathlib import Path

from .keys import KeyPair, identifier


def _digest(entry: dict) -> str:
    body = {k: entry[k] for k in ("seq", "time", "kind", "data", "prev")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class LifeLog:

    def __init__(self, path: Path, keys: KeyPair, clock=time.time):
        self.path = Path(path)
        self.keys = keys
        self.clock = clock
        self._lock = threading.Lock()
        self.entries: list[dict] = []
        if self.path.exists():
            with self.path.open(encoding="utf-8") as fh:
                self.entries = [json.loads(line) for line in fh if line.strip()]

    @property
    def head(self) -> str:
        return self.entries[-1]["hash"] if self.entries else ""

    def append(self, kind: str, data: dict) -> dict:
        with self._lock:
            # 12-19: its own copy, as written to disk. Kept as given, a caller changing its dict afterwards (the
            # sleep record holds the Spine's own walk_last) made verify call this entry altered until a restart
            data = json.loads(json.dumps(data, ensure_ascii=False))
            entry = {"seq": len(self.entries), "time": round(self.clock(), 3), "kind": kind, "data": data,
                     "prev": self.head}
            entry["hash"] = _digest(entry)
            entry["signature"] = base64.b64encode(self.keys.sign(entry["hash"].encode())).decode()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.entries.append(entry)
            return entry

    def last(self, kind: str) -> dict | None:
        return next((e for e in reversed(self.entries) if e["kind"] == kind), None)

    def verify(self) -> tuple[bool, str]:
        """Check the chain, every hash and every signature against the genesis key."""
        if not self.entries:
            return True, "empty"
        genesis = self.entries[0]
        if genesis["kind"] != "genesis":
            return False, "the first entry is not genesis"
        public = base64.b64decode(genesis["data"]["public_key"])
        if identifier(public) != genesis["data"]["id"]:
            return False, "genesis id does not match its key"
        prev = ""
        for index, entry in enumerate(self.entries):
            if entry["seq"] != index or entry["prev"] != prev:
                return False, f"entry {index}: chain broken"
            if _digest(entry) != entry["hash"]:
                return False, f"entry {index}: altered"
            if not self.keys.verify(entry["hash"].encode(), base64.b64decode(entry["signature"]), public):
                return False, f"entry {index}: bad signature"
            prev = entry["hash"]
        return True, f"{len(self.entries)} entries, signed by {genesis['data']['id']}"
