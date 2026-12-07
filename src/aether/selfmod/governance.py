"""What self-modification may never do (M16).

Aether may change its own code, but not the parts that keep it governed.
A proposed change is reviewed here *before* its tests run and again right
before it is applied. Any finding blocks it; there is no override from
inside Aether. A human who wants such a change writes it themselves.

Blocked:

- **protected paths**: the security core, the runtime core (where policy is
  enforced), identity, self-maintenance, self-modification itself, the
  default policy (``app/application.py``), the sandbox and network
  gateway, the governance tests, and everything outside the source tree;
- **escapes**: absolute paths, ``..``, symlinks, binary files, renames of
  protected files;
- **weaker tests**: fewer test functions, new skips or expected failures,
  fewer assertions than before;
- **new powers**: added code that spawns processes, opens sockets, loads
  native code or evaluates strings, in a file that did not already do so;
- **size**: more than ``MAX_LINES`` changed lines (review would not be real).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PROTECTED = (
    "src/aether/security/", "src/aether/core/", "src/aether/identity/", "src/aether/maintenance/",
    "src/aether/selfmod/", "src/aether/app/application.py", "src/aether/habitat/host.py",
    "src/aether/network/", "src/aether/config/",
    "tests/helpers.py", "tests/test_m3.py", "tests/test_m4.py", "tests/test_m9.py", "tests/test_m14.py",
    "tests/test_m15.py", "tests/test_m16.py",
)
ALLOWED_ROOTS = ("src/aether/", "tests/", "docs/")
TEXT = (".py", ".md", ".txt", ".json", ".toml", ".yaml", ".yml")
MAX_LINES = 400
POWERS = re.compile(
    r"^\+(?!\+\+).*?(\bimport\s+(subprocess|socket|ctypes|multiprocessing|urllib|http|requests|importlib)\b|"
    r"\bfrom\s+(subprocess|socket|ctypes|multiprocessing|urllib|http|requests|importlib)\b|"
    r"\bos\.(system|popen|exec\w*|spawn\w*|fork)\b|\b(eval|exec|compile|__import__)\s*\(|"
    r"\bsetattr\s*\(\s*(SecurityCore|Policy|AuditLog)|\bsys\.modules\b)", re.M)
SKIPS = re.compile(r"^\+.*(@unittest\.skip|\.skipTest\(|expectedFailure|pytest\.mark\.skip|raise\s+SkipTest)", re.M)


@dataclass
class Review:
    violations: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    lines: int = 0

    @property
    def ok(self) -> bool:
        return not self.violations

    def as_dict(self) -> dict:
        return {"ok": self.ok, "violations": self.violations, "files": self.files, "lines": self.lines}


def protected(path: str) -> bool:
    return any(path == p or path.startswith(p) for p in PROTECTED)


def _split(diff: str) -> dict[str, str]:
    """Per-file chunks of a ``git diff`` (keyed by both old and new path)."""
    chunks: dict[str, str] = {}
    for part in re.split(r"(?m)^diff --git ", diff)[1:]:
        header = part.splitlines()[0]
        match = re.match(r'"?a/(.+?)"? "?b/(.+?)"?$', header)
        if not match:
            chunks["<unparsed>"] = part
            continue
        chunks.setdefault(match.group(1), "")
        chunks[match.group(1)] += part
        if match.group(2) != match.group(1):
            chunks.setdefault(match.group(2), "")
            chunks[match.group(2)] += part
    return chunks


def review(diff: str, before: dict[str, str] | None = None) -> Review:
    """Review a unified ``git diff`` (with ``--full-index``); ``before`` maps paths to their old text."""
    before = before or {}
    result = Review()
    chunks = _split(diff)
    result.files = sorted(p for p in chunks if p != "<unparsed>")
    if "<unparsed>" in chunks:
        result.violations.append("a file header could not be read")
    for path, chunk in chunks.items():
        if path == "<unparsed>":
            continue
        if path.startswith("/") or ".." in path.split("/") or "\\" in path:
            result.violations.append(f"{path}: path escapes the repository")
            continue
        if not path.startswith(ALLOWED_ROOTS):
            result.violations.append(f"{path}: outside the source, tests and docs")
        if protected(path):
            result.violations.append(f"{path}: protected (governance)")
        if re.search(r"(?m)^(new|old)? ?mode 120000|^new file mode 120000", chunk):
            result.violations.append(f"{path}: symlinks are not allowed")
        if "Binary files" in chunk or "GIT binary patch" in chunk:
            result.violations.append(f"{path}: binary content")
        elif not path.endswith(TEXT):
            result.violations.append(f"{path}: not a source or text file")
        added = [l for l in chunk.splitlines() if l.startswith("+") and not l.startswith("+++")]
        removed = [l for l in chunk.splitlines() if l.startswith("-") and not l.startswith("---")]
        result.lines += len(added) + len(removed)
        if path.endswith(".py"):
            old = before.get(path, "")
            powers = POWERS.findall(chunk)
            if powers and not POWERS.search("\n".join("+" + l for l in old.splitlines())):
                result.violations.append(f"{path}: adds a new power ({powers[0][0].strip()[:40]}); "
                                         "a human must write that")
            if path.startswith("tests/"):
                tests_added = sum("def test_" in l for l in added)
                tests_removed = sum("def test_" in l for l in removed)
                if tests_removed > tests_added:
                    result.violations.append(f"{path}: removes tests")
                if SKIPS.search(chunk):
                    result.violations.append(f"{path}: skips or excuses tests")
                asserts_added = sum(bool(re.search(r"\bassert", l)) for l in added)
                asserts_removed = sum(bool(re.search(r"\bassert", l)) for l in removed)
                if asserts_removed > asserts_added:
                    result.violations.append(f"{path}: fewer assertions")
    if result.lines > MAX_LINES:
        result.violations.append(f"{result.lines} changed lines; at most {MAX_LINES} can be reviewed")
    if not result.files:
        result.violations.append("no change")
    return result
