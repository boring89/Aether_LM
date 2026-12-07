"""Where FileSystem's files live: a local directory, or the sandboxed Habitat (M4)."""

from __future__ import annotations

import posixpath
from pathlib import Path
from typing import Protocol


class FsError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def normalize(path: str) -> str:
    """Workspace-relative POSIX form used in the journal and messages."""
    clean = posixpath.normpath(path.replace("\\", "/"))
    if clean.startswith("../") or clean == ".." or clean.startswith("/"):
        raise FsError("UNSAFE", f"{path} is outside the workspace")
    return clean


class Backend(Protocol):
    root: Path  # host path of the files (watchers and filters read it)

    def stat(self, path: str) -> dict: ...
    def read_bytes(self, path: str) -> bytes: ...
    def write_bytes(self, path: str, data: bytes, append: bool = False) -> int: ...
    def delete(self, path: str) -> None: ...
    def list(self, path: str) -> list[str]: ...


class LocalBackend:
    """Files in a host directory; confinement is checked here (symlinks resolved)."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def _resolve(self, path: str) -> Path:
        candidate = (self.root / path).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise FsError("UNSAFE", f"{path} is outside the workspace")
        return candidate

    def stat(self, path: str) -> dict:
        target = self._resolve(path)
        return {"exists": target.exists(), "is_file": target.is_file(), "is_dir": target.is_dir(),
                "size": target.stat().st_size if target.is_file() else 0}

    def read_bytes(self, path: str) -> bytes:
        target = self._resolve(path)
        if not target.is_file():
            raise FsError("NOT_FOUND", f"file not found: {path}")
        return target.read_bytes()

    def write_bytes(self, path: str, data: bytes, append: bool = False) -> int:
        target = self._resolve(path)
        if target == self.root or target.is_dir():
            raise FsError("UNSUPPORTED", f"{path} is a directory")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab" if append else "wb") as fh:
            fh.write(data)
        return target.stat().st_size

    def delete(self, path: str) -> None:
        target = self._resolve(path)
        if not target.is_file():
            raise FsError("NOT_FOUND", f"file not found: {path}")
        target.unlink()

    def list(self, path: str) -> list[str]:
        target = self._resolve(path)
        if not target.is_dir():
            raise FsError("NOT_FOUND", f"directory not found: {path}")
        return sorted(f"{p.name}/" if p.is_dir() else p.name for p in target.iterdir() if not p.name.startswith("."))


class HabitatBackend:
    """Files inside the sandboxed habitat; every operation crosses the process boundary."""

    def __init__(self, habitat):
        self.habitat = habitat
        self.root = habitat.root

    def _call(self, op: str, **params):
        from aether.habitat import HabitatError

        try:
            return self.habitat.call(op, **params)
        except HabitatError as exc:
            raise FsError(exc.code, str(exc)) from exc

    def stat(self, path: str) -> dict:
        return self._call("fs.stat", path=path)

    def read_bytes(self, path: str) -> bytes:
        import base64
        return base64.b64decode(self._call("fs.read", path=path)["data"])

    def write_bytes(self, path: str, data: bytes, append: bool = False) -> int:
        import base64
        return self._call("fs.write", path=path, data=base64.b64encode(data).decode("ascii"), append=append)["bytes"]

    def delete(self, path: str) -> None:
        self._call("fs.delete", path=path)

    def list(self, path: str) -> list[str]:
        return self._call("fs.list", path=path)["entries"]
