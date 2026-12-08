"""Where a self-change is made and tested (M16): a git worktree and a sandbox.

Each proposal gets its own branch ``aether/self/<id>`` in a worktree under
``<data>/selfmod/<id>``, made from the current commit; the user's checkout is
never touched until a change is applied. Edits come as SEARCH/REPLACE blocks.
The test suite runs in the worktree under ``sandbox-exec`` (built into
macOS): no network except localhost, no writes outside the worktree and the
temporary directories, a throwaway data directory and a time limit.

A change passes when it introduces **no new failing tests** compared with
the same suite on the base commit (some tests cannot run inside a sandbox,
such as the habitat's own nested sandbox; those fail on both sides).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# tolerant of what models add: **FILE:** / `path`, a ``` fence between the path and the markers, spaces
BLOCK = re.compile(r"(?:#+\s*)?(?i:file|path):?\**:?\s*`?(?P<path>[^\s`*]+)`?\**[ \t]*\n(?:```[\w+-]*[ \t]*\n)?"
                   r"[ \t]*<<<<<<<[ \t]*SEARCH[ \t]*\n(?P<search>.*?)\n?[ \t]*=======[ \t]*\n"
                   r"(?P<replace>.*?)\n?[ \t]*>>>>>>>[ \t]*REPLACE", re.S)
THINK = re.compile(r"<think>.*?</think>", re.S)
RESULT = re.compile(r"^(FAIL|ERROR): (\w+) \(([\w.]+)\)", re.M)


class SelfModError(RuntimeError):
    pass


def git(repo: Path, *args: str, check: bool = True, timeout: float = 60) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)
    if check and done.returncode != 0:
        raise SelfModError(f"git {' '.join(args[:2])}: {done.stderr.strip()[:300]}")
    return done.stdout


def apply_edits(root: Path, text: str, new_files: tuple[str, ...] = (),
                base: str | None = None) -> tuple[list[str], list[str]]:
    """Apply SEARCH/REPLACE blocks inside ``root``; returns (changed paths, problems).

    A block for a file that does not exist yet but is one of ``new_files`` creates it from REPLACE,
    whatever its SEARCH says (models often "search" an empty or imagined file). With ``base`` (the
    commit the proposal started from), an empty SEARCH may also rewrite a file that this proposal
    itself created: a model fixing its own new test writes the whole file again.
    """
    changed, problems = [], []
    text = THINK.sub("", text.replace("\r\n", "\n"))
    blocks = list(BLOCK.finditer(text))
    if not blocks:
        if DIFF.search(text):  # some models answer with a unified diff instead: let git try it
            return apply_diff(root, text)
        return [], ["no edit blocks found"]
    for block in blocks:
        relative = block.group("path").strip().strip("`")
        target = (root / relative).resolve()
        if not str(target).startswith(str(root.resolve()) + os.sep):
            problems.append(f"{relative}: outside the repository")
            continue
        search, replace = block.group("search"), block.group("replace")
        if not search.strip() or (not target.exists() and relative in new_files):
            own = (base is not None and target.is_file() and not search.strip() and subprocess.run(
                ["git", "-C", str(root), "cat-file", "-e", f"{base}:{relative}"], capture_output=True).returncode != 0)
            if target.exists() and not own:
                problems.append(f"{relative}: exists; an empty SEARCH only creates new files")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(replace.rstrip("\n") + "\n")
        else:
            if not target.is_file():
                problems.append(f"{relative}: no such file")
                continue
            content = target.read_text()
            count = content.count(search)
            if count == 1:
                target.write_text(content.replace(search, replace, 1))
            else:
                shifted = reindented(content, search, replace) if count == 0 else None
                if shifted is None:
                    problems.append(f"{relative}: SEARCH text found {count} times, must be exactly once")
                    continue
                target.write_text(shifted)
        if relative not in changed:
            changed.append(relative)
    return changed, problems


DIFF = re.compile(r"^--- (?:a/)?\S+\n\+\+\+ (?:b/)?\S+\n@@", re.M)


def apply_diff(root: Path, text: str) -> tuple[list[str], list[str]]:
    """Apply a unified diff with ``git apply`` (paths checked first); returns (changed, problems)."""
    lines = [line for line in text.split("\n") if not line.startswith("```")]
    body = "\n".join(lines[next(i for i, line in enumerate(lines) if line.startswith("--- ")):]).rstrip() + "\n"
    paths = sorted({p for p in re.findall(r"^\+\+\+ (?:b/)?(\S+)", body, re.M) if p != "/dev/null"})
    for relative in paths:
        target = (root / relative).resolve()
        if not str(target).startswith(str(root.resolve()) + os.sep):
            return [], [f"{relative}: outside the repository"]
    patch = root / ".aether-edit.patch"
    patch.write_text(body)
    try:
        done = subprocess.run(["git", "-C", str(root), "apply", "--recount", "--whitespace=nowarn",
                               "-p1" if re.search(r"^\+\+\+ b/", body, re.M) else "-p0", patch.name],
                              capture_output=True, text=True, timeout=60)
    finally:
        patch.unlink(missing_ok=True)
    if done.returncode != 0:
        return [], [f"the diff did not apply: {done.stderr.strip()[:300]} (use SEARCH/REPLACE blocks)"]
    return paths, []


def reindented(content: str, search: str, replace: str) -> str | None:
    """Models often get the indentation of SEARCH wrong by a constant amount. Find the one place
    where the lines match ignoring that shift, and shift REPLACE the same way; None if not exactly one."""
    lines, wanted = content.split("\n"), search.strip("\n").split("\n")
    if not any(w.strip() for w in wanted):
        return None

    def indent(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    first = next(i for i, w in enumerate(wanted) if w.strip())
    hits = []
    for start in range(len(lines) - len(wanted) + 1):
        window = lines[start:start + len(wanted)]
        if any(a.strip() != b.strip() for a, b in zip(window, wanted)):
            continue
        shift = indent(window[first]) - indent(wanted[first])
        if all(not b.strip() or indent(a) - indent(b) == shift for a, b in zip(window, wanted)):
            hits.append((start, shift))
    if len(hits) != 1:
        return None
    start, shift = hits[0]
    new = []
    for line in replace.strip("\n").split("\n"):
        if not line.strip():
            new.append("")
        elif shift >= 0:
            new.append(" " * shift + line)
        else:
            new.append(line[min(-shift, indent(line)):])
    return "\n".join(lines[:start] + new + lines[start + len(wanted):])


def sandbox_profile(writable: list[Path], readable_home: list[Path] = ()) -> str:
    """Writes only to ``writable``; inside the home directory, reads only ``writable`` + ``readable_home``
    (M21: a test written by the model cannot read the user's keys, mail or documents)."""
    allowed = "\n".join(f'        (require-not (subpath "{p}"))' for p in writable)
    home = Path.home().resolve()
    readable = " ".join(f'(subpath "{p}")' for p in [*writable, *readable_home])
    return f"""(version 1)
(allow default)
(deny file-read* (subpath "{home}"))
(allow file-read* (literal "{home}") {readable})
(allow file-read-metadata)
(deny network-outbound (remote ip "*:*"))
(allow network-outbound (remote ip "localhost:*"))
(deny network-inbound (local ip "*:*"))
(allow network-inbound (local ip "localhost:*"))
(deny file-write*
    (require-all
{allowed}
        (require-not (subpath "/dev"))))
"""


def run_tests(tree: Path, data_bin: Path | None = None, timeout: float = 600) -> dict:
    """The suite in ``tree``, sandboxed; returns {"ran", "failed": [ids], "ok", "output"}."""
    scratch = Path(tempfile.mkdtemp(prefix="aether-selftest-"))
    try:
        data = scratch / "data"
        (data / "bin").mkdir(parents=True)
        if data_bin is not None and data_bin.is_dir():  # prebuilt helpers: no compiler inside the sandbox
            for helper in data_bin.iterdir():
                if helper.is_file():
                    shutil.copy2(helper, data / "bin" / helper.name)
        profile = scratch / "test.sb"
        runtime = Path(sys.prefix).resolve()  # the venv (its python links to the base install)
        profile.write_text(sandbox_profile([tree.resolve(), scratch.resolve()],
                                           [runtime, Path(sys.base_prefix).resolve()]))
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(scratch), "AETHER_DATA_DIR": str(data),
               "PYTHONPATH": f"{tree / 'src'}{os.pathsep}{tree / 'tests'}", "PYTHONDONTWRITEBYTECODE": "1",
               "TMPDIR": str(scratch)}
        command = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
        if Path(SANDBOX_EXEC).exists():
            command = [SANDBOX_EXEC, "-f", str(profile), *command]
        try:
            done = subprocess.run(command, cwd=tree, env=env, capture_output=True, text=True, timeout=timeout)
            output = done.stdout + done.stderr
        except subprocess.TimeoutExpired as exc:
            output = (exc.stdout or "") + (exc.stderr or "") if isinstance(exc.stdout, str) else ""
            return {"ran": 0, "failed": ["<timeout>"], "ok": False, "output": output[-3000:]}
        ran = re.search(r"^Ran (\d+) tests?", output, re.M)
        failed = sorted({m.group(3) if m.group(3).endswith("." + m.group(2)) else f"{m.group(3)}.{m.group(2)}"
                         for m in RESULT.finditer(output)})
        if ran is None:
            failed.append("<suite did not run>")
        return {"ran": int(ran.group(1)) if ran else 0, "failed": failed, "ok": not failed,
                "output": output[-3000:]}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


class Workspace:
    """Worktrees of the repository at ``repo`` for proposals, under ``root``."""

    def __init__(self, repo: Path, root: Path, data_bin: Path | None = None):
        self.repo = Path(repo).resolve()
        self.root = Path(root)
        self.data_bin = data_bin
        self._baselines: dict[str, dict] = {}

    def head(self) -> str:
        return git(self.repo, "rev-parse", "HEAD").strip()

    def create(self, pid: str) -> Path:
        tree = self.root / pid
        if tree.exists():
            raise SelfModError(f"{tree} exists")
        self.root.mkdir(parents=True, exist_ok=True)
        git(self.repo, "worktree", "add", "-q", "-b", f"aether/self/{pid}", str(tree), "HEAD")
        return tree

    def has_changes(self, tree: Path) -> bool:
        return bool(git(tree, "status", "--porcelain").strip())

    def commit(self, tree: Path, message: str) -> str:
        git(tree, "add", "-A")
        git(tree, "-c", "user.name=Aether", "-c", "user.email=aether@localhost", "commit", "-q", "-m", message)
        return git(tree, "rev-parse", "HEAD").strip()

    def diff(self, tree: Path, base: str, head: str = "HEAD") -> str:
        return git(tree, "diff", "--full-index", base, head)

    def before(self, tree: Path, base: str, paths: list[str]) -> dict[str, str]:
        texts = {}
        for path in paths:
            texts[path] = git(tree, "show", f"{base}:{path}", check=False)
        return texts

    def baseline(self, base: str) -> dict:
        """The suite's result on the base commit (cached), so pre-existing failures are not blamed."""
        if base not in self._baselines:
            tree = Path(tempfile.mkdtemp(prefix="aether-base-")) / "tree"
            git(self.repo, "worktree", "add", "-q", "--detach", str(tree), base)
            try:
                self._baselines[base] = run_tests(tree, self.data_bin)
            finally:
                git(self.repo, "worktree", "remove", "--force", str(tree), check=False)
                shutil.rmtree(tree.parent, ignore_errors=True)
        return self._baselines[base]

    def remove(self, pid: str, branch: bool = True) -> None:
        tree = self.root / pid
        git(self.repo, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)
        if branch:
            git(self.repo, "branch", "-D", f"aether/self/{pid}", check=False)
