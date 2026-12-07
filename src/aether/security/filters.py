"""Action filters: rules on a request's parameters, not only its name (M3).

A filter returns None (no objection), or a Verdict that denies the request or
escalates it to HIGH risk, which needs the user's approval.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping

DENY = "deny"
ESCALATE = "escalate"


@dataclass(frozen=True)
class Verdict:
    action: str
    code: str
    reason: str


class ActionFilter:
    """Base class. ``pattern`` selects the capabilities the filter applies to."""

    pattern = "*"

    def applies(self, capability: str) -> bool:
        return fnmatchcase(capability, self.pattern)

    def check(self, component: str, capability: str, params: Any) -> Verdict | None:
        raise NotImplementedError


SECRET_PATTERNS = (
    ".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*",
    "*credential*", "*secret*", "*password*", ".ssh", ".git", ".gnupg", ".aws", ".netrc",
)


class PathFilter(ActionFilter):
    """Paths must be relative, stay below the root and avoid secret-looking files."""

    def __init__(self, pattern: str = "*", fields: tuple[str, ...] = ("path",),
                 secrets: tuple[str, ...] = SECRET_PATTERNS):
        self.pattern = pattern
        self.fields = fields
        self.secrets = secrets

    def check(self, component, capability, params):
        if not isinstance(params, Mapping):
            return None
        for field in self.fields:
            path = params.get(field)
            if not isinstance(path, str):
                continue
            problem = self.problem(path)
            if problem is not None:
                return Verdict(DENY, *problem)
        return None

    def problem(self, path: str) -> tuple[str, str] | None:
        if "\x00" in path:
            return "UNSAFE", "path contains a NUL byte"
        if path.startswith(("/", "\\", "~")) or PureWindowsPath(path).drive:
            return "UNSAFE", f"absolute path {path!r} is not allowed; use a workspace-relative path"
        parts = PurePosixPath(path.replace("\\", "/")).parts
        if ".." in parts:
            return "UNSAFE", f"path {path!r} leaves the workspace"
        for part in parts:
            name = part.lower()
            if any(fnmatchcase(name, pattern) for pattern in self.secrets):
                return "SECRET", f"{path!r} looks like a secret or system file"
        return None


class SizeFilter(ActionFilter):

    def __init__(self, pattern: str, field: str = "content", max_chars: int = 100_000):
        self.pattern = pattern
        self.field = field
        self.max_chars = max_chars

    def check(self, component, capability, params):
        value = params.get(self.field) if isinstance(params, Mapping) else None
        if isinstance(value, str) and len(value) > self.max_chars:
            return Verdict(DENY, "TOO_LARGE", f"{self.field} is {len(value)} characters; limit {self.max_chars}")
        return None


class OverwriteFilter(ActionFilter):
    """Overwriting a large existing file is escalated to HIGH (needs approval)."""

    def __init__(self, root: str | Path, pattern: str = "FileSystem.WriteFile", threshold_bytes: int = 20_000):
        self.root = Path(root).resolve()
        self.pattern = pattern
        self.threshold_bytes = threshold_bytes

    def check(self, component, capability, params):
        path = params.get("path") if isinstance(params, Mapping) else None
        if not isinstance(path, str) or params.get("append"):
            return None
        target = (self.root / path)
        try:
            size = target.stat().st_size if target.is_file() else 0
        except OSError:
            return None
        if size > self.threshold_bytes:
            return Verdict(ESCALATE, "LARGE_OVERWRITE", f"overwrites {path} ({size} bytes)")
        return None
