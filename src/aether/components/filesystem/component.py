"""FileSystem component: read-only access to one workspace directory.

Replaces the Phase 1 ReadFileTool. Exposed as Capabilities so that
SecurityCore decides who may use it, and confined to ``root``.
"""

from __future__ import annotations

from pathlib import Path

from ...core import AbstractComponent, ComponentError, Result, Schema


READ_FILE = "FileSystem.ReadFile"
LIST_DIR = "FileSystem.ListDir"


class FileSystem(AbstractComponent):
    name = "FileSystem"

    def __init__(self, root: str | Path, max_chars: int = 20_000, max_entries: int = 200):
        super().__init__()
        self.root = Path(root).resolve()
        self.max_chars = max_chars
        self.max_entries = max_entries

    def define(self, dmz):
        dmz.capability(
            READ_FILE,
            Schema.struct(path=Schema(str, description="File path relative to the workspace")),
            "Read a UTF-8 text file from the Aether workspace",
        )
        dmz.capability(
            LIST_DIR,
            Schema.struct(path=Schema(str, optional=True, description="Directory relative to the workspace")),
            "List the files in a workspace directory",
        )

    def on_initialize(self):
        self.root.mkdir(parents=True, exist_ok=True)

    def on_request(self, name, params):
        if name == READ_FILE:
            return self._read_file(params["path"])
        if name == LIST_DIR:
            return self._list_dir(params.get("path", "."))
        return super().on_request(name, params)

    def _resolve(self, path: str) -> Path | None:
        candidate = (self.root / path).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            return None
        return candidate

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
