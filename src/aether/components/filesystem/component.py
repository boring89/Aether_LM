"""FileSystem component: access to one workspace.

Exposed as Capabilities so that SecurityCore decides who may use what, and
confined to the workspace root. Every write and delete is journaled and can be
rolled back (M3). The files live in a Backend: a local directory, or since M4
the sandboxed Habitat, where the confinement is enforced by the kernel.
"""

from __future__ import annotations

from pathlib import Path

from ...core import AbstractComponent, ComponentError, Result, Schema
from ...security import Risk
from .backend import Backend, FsError, LocalBackend, normalize
from .journal import Journal


READ_FILE = "FileSystem.ReadFile"
LIST_DIR = "FileSystem.ListDir"
WRITE_FILE = "FileSystem.WriteFile"
DELETE_FILE = "FileSystem.DeleteFile"
ROLLBACK = "FileSystem.Rollback"
JOURNAL = "FileSystem.Journal"


class FileSystem(AbstractComponent):
    name = "FileSystem"

    def __init__(self, root: str | Path | None = None, max_chars: int = 20_000, max_entries: int = 200,
                 journal: Journal | None = None, backend: Backend | None = None):
        super().__init__()
        if backend is None:
            if root is None:
                raise ValueError("FileSystem needs a root or a backend")
            backend = LocalBackend(root)
        self.backend = backend
        self.root = backend.root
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
        if isinstance(self.backend, LocalBackend):
            self.root.mkdir(parents=True, exist_ok=True)

    def on_request(self, name, params):
        try:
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
        except FsError as exc:
            return self.reject(exc.code, str(exc))
        return super().on_request(name, params)

    def _read_file(self, path: str) -> Result:
        data = self.backend.read_bytes(path)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return self.reject("UNSUPPORTED", f"{path} is not a UTF-8 text file")

        message = ""
        if len(text) > self.max_chars:
            text = text[: self.max_chars]
            message = f"truncated to {self.max_chars} characters"

        return Result.completed(source=self.name, value=text, message=message)

    def _list_dir(self, path: str) -> Result:
        entries = self.backend.list(path)

        message = ""
        if len(entries) > self.max_entries:
            entries = entries[: self.max_entries]
            message = f"showing first {self.max_entries} entries"

        return Result.completed(source=self.name, value=entries, message=message)

    def _previous(self, path: str) -> bytes | None:
        info = self.backend.stat(path)
        if info["is_dir"]:
            raise FsError("UNSUPPORTED", f"{path} is a directory")
        return self.backend.read_bytes(path) if info["is_file"] else None

    def _write_file(self, path: str, content: str, append: bool) -> Result:
        relative = normalize(path)
        if relative == ".":
            raise FsError(ComponentError.UNSAFE, f"{path} is not a file path")
        previous = self._previous(relative)
        data = content.encode("utf-8")
        # Journal first: a crash after this point leaves a change that can still be undone.
        entry = self.journal.record("write", relative, previous, self.requester or "")
        size = self.backend.write_bytes(relative, data, append=append)
        return Result.completed(source=self.name, value={"journal_id": entry.id, "bytes": size},
                                message=f"wrote {relative}; undo with journal id {entry.id}")

    def _delete_file(self, path: str) -> Result:
        relative = normalize(path)
        previous = self._previous(relative)
        if previous is None:
            return self.reject(ComponentError.NOT_FOUND, f"file not found: {path}")
        entry = self.journal.record("delete", relative, previous, self.requester or "")
        self.backend.delete(relative)
        return Result.completed(source=self.name, value={"journal_id": entry.id},
                                message=f"deleted {relative}; restore with journal id {entry.id}")

    def _rollback(self, entry_id: int) -> Result:
        entry = self.journal.get(entry_id)
        if entry is None:
            return self.reject(ComponentError.NOT_FOUND, f"no journal entry {entry_id}")
        if entry.rolled_back:
            return self.reject("ALREADY_UNDONE", f"journal entry {entry_id} was already rolled back")

        current = self._previous(entry.path)
        previous = self.journal.previous(entry_id)
        if previous is None:
            if current is not None:
                self.backend.delete(entry.path)
        else:
            self.backend.write_bytes(entry.path, previous)
        undo = self.journal.record("rollback", entry.path, current, self.requester or "",
                                   note=f"undo of #{entry_id}")
        self.journal.mark_rolled_back(entry_id)
        return Result.completed(source=self.name, value={"journal_id": undo.id},
                                message=f"restored {entry.path} to before change #{entry_id}")
