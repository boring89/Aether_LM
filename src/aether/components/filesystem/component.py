"""FileSystem component: access to one workspace directory.

Exposed as Capabilities so that SecurityCore decides who may use what, and
confined to ``root`` (symlinks are resolved before the check). Every write
and delete is journaled and can be rolled back (M3).
"""

from __future__ import annotations

from pathlib import Path

from ...core import AbstractComponent, ComponentError, Result, Schema
from ...security import Risk
from .journal import Journal


READ_FILE = "FileSystem.ReadFile"
LIST_DIR = "FileSystem.ListDir"
WRITE_FILE = "FileSystem.WriteFile"
DELETE_FILE = "FileSystem.DeleteFile"
ROLLBACK = "FileSystem.Rollback"
JOURNAL = "FileSystem.Journal"


class FileSystem(AbstractComponent):
    name = "FileSystem"

    def __init__(self, root: str | Path, max_chars: int = 20_000, max_entries: int = 200,
                 journal: Journal | None = None):
        super().__init__()
        self.root = Path(root).resolve()
        self.max_chars = max_chars
        self.max_entries = max_entries
        self.journal = journal if journal is not None else Journal()

    def define(self, dmz):
        path = Schema(str, description="File path relative to the workspace")
        dmz.capability(READ_FILE, Schema.struct(path=path),
                       "Read a UTF-8 text file from the Aether workspace", Risk.LOW)
        dmz.capability(
            LIST_DIR,
            Schema.struct(path=Schema(str, optional=True, description="Directory relative to the workspace")),
            "List the files in a workspace directory",
            Risk.LOW,
        )
        dmz.capability(
            WRITE_FILE,
            Schema.struct(
                path=path,
                content=Schema(str, description="Full UTF-8 text to write"),
                append=Schema(bool, optional=True, description="Append instead of replacing"),
            ),
            "Write a UTF-8 text file in the workspace (the old version is kept and can be restored)",
            Risk.MEDIUM,
        )
        dmz.capability(DELETE_FILE, Schema.struct(path=path),
                       "Delete a workspace file (needs the user's approval; can be restored)", Risk.HIGH)
        dmz.capability(ROLLBACK, Schema.struct(id=Schema(int, description="Journal entry id")),
                       "Undo one journaled change to the workspace", Risk.LOW)
        dmz.capability(JOURNAL, Schema.struct(limit=Schema(int, minimum=1, maximum=100, optional=True)),
                       "List recent changes to the workspace", Risk.LOW)

    def on_initialize(self):
        self.root.mkdir(parents=True, exist_ok=True)

    def on_request(self, name, params):
        if name == READ_FILE:
            return self._read_file(params["path"])
        if name == LIST_DIR:
            return self._list_dir(params.get("path", "."))
        if name == WRITE_FILE:
            return self._write_file(params["path"], params["content"], params.get("append", False))
        if name == DELETE_FILE:
            return self._delete_file(params["path"])
        if name == ROLLBACK:
            return self._rollback(params["id"])
        if name == JOURNAL:
            entries = self.journal.recent(params.get("limit", 20))
            return Result.completed(source=self.name, value=[e.as_dict() for e in entries])
        return super().on_request(name, params)

    def _resolve(self, path: str) -> Path | None:
        candidate = (self.root / path).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            return None
        return candidate

    def _relative(self, target: Path) -> str:
        return target.relative_to(self.root).as_posix()

    def _read_file(self, path: str) -> Result:
        target = self._resolve(path)
        if target is None:
            return self.reject(ComponentError.UNSAFE, f"{path} is outside the workspace")
        if not target.is_file():
            return self.reject(ComponentError.NOT_FOUND, f"file not found: {path}")

        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return self.reject("UNSUPPORTED", f"{path} is not a UTF-8 text file")

        message = ""
        if len(text) > self.max_chars:
            text = text[: self.max_chars]
            message = f"truncated to {self.max_chars} characters"

        return Result.completed(source=self.name, value=text, message=message)

    def _list_dir(self, path: str) -> Result:
        target = self._resolve(path)
        if target is None:
            return self.reject(ComponentError.UNSAFE, f"{path} is outside the workspace")
        if not target.is_dir():
            return self.reject(ComponentError.NOT_FOUND, f"directory not found: {path}")

        entries = sorted(
            f"{p.name}/" if p.is_dir() else p.name
            for p in target.iterdir()
            if not p.name.startswith(".")
        )

        message = ""
        if len(entries) > self.max_entries:
            entries = entries[: self.max_entries]
            message = f"showing first {self.max_entries} entries"

        return Result.completed(source=self.name, value=entries, message=message)

    def _write_file(self, path: str, content: str, append: bool) -> Result:
        target = self._resolve(path)
        if target is None or target == self.root:
            return self.reject(ComponentError.UNSAFE, f"{path} is outside the workspace")
        if target.is_dir():
            return self.reject("UNSUPPORTED", f"{path} is a directory")

        previous = target.read_bytes() if target.is_file() else None
        entry = self.journal.record("write", self._relative(target), previous, self.requester or "")
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        if append and previous is not None:
            data = previous + data
        target.write_bytes(data)
        return Result.completed(source=self.name, value={"journal_id": entry.id, "bytes": len(data)},
                                message=f"wrote {self._relative(target)}; undo with journal id {entry.id}")

    def _delete_file(self, path: str) -> Result:
        target = self._resolve(path)
        if target is None:
            return self.reject(ComponentError.UNSAFE, f"{path} is outside the workspace")
        if not target.is_file():
            return self.reject(ComponentError.NOT_FOUND, f"file not found: {path}")

        entry = self.journal.record("delete", self._relative(target), target.read_bytes(), self.requester or "")
        target.unlink()
        return Result.completed(source=self.name, value={"journal_id": entry.id},
                                message=f"deleted {path}; restore with journal id {entry.id}")

    def _rollback(self, entry_id: int) -> Result:
        entry = self.journal.get(entry_id)
        if entry is None:
            return self.reject(ComponentError.NOT_FOUND, f"no journal entry {entry_id}")
        if entry.rolled_back:
            return self.reject("ALREADY_UNDONE", f"journal entry {entry_id} was already rolled back")

        target = self._resolve(entry.path)
        if target is None:
            return self.reject(ComponentError.UNSAFE, f"{entry.path} is outside the workspace")

        current = target.read_bytes() if target.is_file() else None
        undo = self.journal.record("rollback", entry.path, current, self.requester or "",
                                   note=f"undo of #{entry_id}")
        previous = self.journal.previous(entry_id)
        if previous is None:
            if target.is_file():
                target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(previous)
        self.journal.mark_rolled_back(entry_id)
        return Result.completed(source=self.name, value={"journal_id": undo.id},
                                message=f"restored {entry.path} to before change #{entry_id}")
