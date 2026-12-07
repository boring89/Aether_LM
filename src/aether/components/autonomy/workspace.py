"""WorkspaceWatcher: notices files appearing or changing in the workspace (M2).

Polling, not OS notifications, so it behaves the same everywhere. A change is
reported only once the file has stopped changing for one scan, so a file
that is still being written is not read half-way. The index is saved, so
files added while Aether was off are noticed on the next start.
"""

from __future__ import annotations

import json
from pathlib import Path

from ...core import AbstractComponent, Schema


FILE_ADDED = "Workspace.FileAdded"
FILE_CHANGED = "Workspace.FileChanged"
FILE_REMOVED = "Workspace.FileRemoved"

Signature = tuple[int, int]  # (mtime_ns, size)


class WorkspaceWatcher(AbstractComponent):
    name = "Workspace"
    tick_interval = 2.0

    def __init__(self, root: str | Path, index_path: str | Path | None = None, *,
                 announce_existing: bool = False, max_files: int = 2000):
        super().__init__()
        self.root = Path(root).resolve()
        self.index_path = Path(index_path) if index_path is not None else None
        self.announce_existing = announce_existing
        self.max_files = max_files
        self._known: dict[str, Signature] = {}
        self._pending: dict[str, Signature] = {}

    def define(self, dmz):
        file_info = Schema.struct(path=str, size=int)
        dmz.event(FILE_ADDED, file_info, "A new file appeared in the workspace")
        dmz.event(FILE_CHANGED, file_info, "A workspace file changed")
        dmz.event(FILE_REMOVED, Schema.struct(path=str), "A workspace file was removed")

    def on_initialize(self):
        self.root.mkdir(parents=True, exist_ok=True)
        loaded = self._load_index()
        if loaded is not None:
            self._known = loaded
        elif not self.announce_existing:
            self._known = self.scan()
            self._save_index()

    def scan(self) -> dict[str, Signature]:
        found: dict[str, Signature] = {}
        for path in sorted(self.root.rglob("*")):
            relative = path.relative_to(self.root)
            if any(part.startswith(".") for part in relative.parts) or not path.is_file():
                continue
            stat = path.stat()
            found[relative.as_posix()] = (stat.st_mtime_ns, stat.st_size)
            if len(found) >= self.max_files:
                break
        return found

    def tick(self):
        current = self.scan()
        changed = False

        for path, signature in current.items():
            if self._known.get(path) == signature:
                self._pending.pop(path, None)
                continue
            if self._pending.get(path) != signature:
                self._pending[path] = signature  # wait one more scan for it to settle
                continue

            del self._pending[path]
            event = FILE_CHANGED if path in self._known else FILE_ADDED
            self._known[path] = signature
            changed = True
            self.log.info("%s %s", event, path)
            self.push(event, {"path": path, "size": signature[1]})

        for path in [p for p in self._known if p not in current]:
            del self._known[path]
            self._pending.pop(path, None)
            changed = True
            self.push(FILE_REMOVED, {"path": path})

        if changed:
            self._save_index()

    def _load_index(self) -> dict[str, Signature] | None:
        if self.index_path is None or not self.index_path.is_file():
            return None
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            return {path: (int(sig[0]), int(sig[1])) for path, sig in data.items()}
        except (ValueError, TypeError, IndexError, OSError) as exc:
            self.log.warning("ignoring unreadable index %s: %s", self.index_path, exc)
            return None

    def _save_index(self) -> None:
        if self.index_path is None:
            return
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(json.dumps(self._known), encoding="utf-8")
