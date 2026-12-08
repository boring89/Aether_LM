"""A digital twin of the workspace (M17).

``Twin`` makes a copy-on-write clone of the workspace with APFS ``clonefile``
(``cp -c``, built into macOS): instant and free until something changes. A
rehearsal acts on the twin; ``effects`` then says exactly what it did to the
files, which is what Aether shows, judges and finally applies for real.
"""

from __future__ import annotations

import difflib
import hashlib
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

SKIP = {".aether", "__pycache__", ".DS_Store"}


def _tree(root: Path) -> dict[str, str]:
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not any(part in SKIP for part in path.relative_to(root).parts):
            files[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


@dataclass
class Effects:
    created: dict[str, str] = field(default_factory=dict)      # path -> new text
    modified: dict[str, tuple] = field(default_factory=dict)   # path -> (old text, new text)
    deleted: dict[str, str] = field(default_factory=dict)      # path -> old text

    @property
    def empty(self) -> bool:
        return not (self.created or self.modified or self.deleted)

    def paths(self) -> list[str]:
        return sorted({*self.created, *self.modified, *self.deleted})

    def describe(self, limit: int = 400) -> str:
        if self.empty:
            return "no change to any file"
        lines = []
        for path, text in self.created.items():
            lines.append(f"create {path} ({len(text)} chars): {text[:limit]!r}")
        for path, (old, new) in self.modified.items():
            # a line diff, not the whole new text: a reader (the judge, the user) must see what is
            # new and what is gone, and not take the lines that were kept for lines that were added
            old_lines, new_lines = old.splitlines(), new.splitlines()
            added = [l for l in difflib.ndiff(old_lines, new_lines) if l.startswith("+ ")]
            removed = [l for l in difflib.ndiff(old_lines, new_lines) if l.startswith("- ")]
            show = lambda found: repr([l[2:] for l in found])[:limit]
            lines.append(f"change {path}: {len(old_lines)} -> {len(new_lines)} lines; "
                         f"{len(old_lines) - len(removed)} existing lines kept as they were"
                         + (f"; lines added: {show(added)}" if added else "; no lines added")
                         + (f"; {len(removed)} existing lines removed or changed: {show(removed)}" if removed
                            else "; only additions"))
        for path, old in self.deleted.items():
            lines.append(f"delete {path} ({len(old)} chars)")
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {"created": sorted(self.created), "modified": sorted(self.modified), "deleted": sorted(self.deleted)}


class Twin:

    def __init__(self, source: Path):
        self.source = Path(source).resolve()
        self.dir = Path(tempfile.mkdtemp(prefix="aether-twin-")) / "world"
        self._before = _tree(self.source)
        done = subprocess.run(["/bin/cp", "-c", "-R", str(self.source), str(self.dir)], capture_output=True)
        if done.returncode != 0:  # not APFS: a plain copy
            shutil.copytree(self.source, self.dir, ignore=shutil.ignore_patterns(*SKIP))
        for skipped in SKIP:
            shutil.rmtree(self.dir / skipped, ignore_errors=True)

    def effects(self) -> Effects:
        after = _tree(self.dir)
        effects = Effects()
        for path, digest in after.items():
            if path not in self._before:
                effects.created[path] = _text(self.dir / path) or ""
            elif self._before[path] != digest:
                effects.modified[path] = (_text(self.source / path) or "", _text(self.dir / path) or "")
        for path in self._before:
            if path not in after:
                effects.deleted[path] = _text(self.source / path) or ""
        return effects

    def drifted(self) -> bool:
        """Whether the real workspace changed since the twin was made (then a rehearsal is stale)."""
        return _tree(self.source) != self._before

    def close(self) -> None:
        shutil.rmtree(self.dir.parent, ignore_errors=True)

    def __enter__(self) -> Twin:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
