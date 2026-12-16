"""Updates applied at sleep (M43 S2, docs/m43.md §6.1): a tested change waits until she sleeps, then goes in.

1. ``scripts/stage_update.py REF`` (by hand) checks that REF only adds to the running checkout's HEAD, runs the full
   suite at REF in a scratch worktree, and writes ``data/updates/pending.json`` (base, commit, what, the suite's
   last line).
2. At her next sleep, the drives add a last step, ``update``. It asks the daemon's hook, which applies only when
   the restart rules hold (as for a hand restart, 12-16):
   - the newest conversation message is the assistant's (no one waits for her answer);
   - no VM of hers runs;
   - the model server is idle.
   Then the checkout is fast-forwarded to the commit (``git merge --ff-only``, nothing else), the life log
   gets ``updated`` with both versions, the pending file moves to ``applied/``, and the daemon exits with
   ``RESTART`` so launchd starts it again in the new version. She wakes from a slightly longer sleep.
3. When a rule does not hold, nothing happens and the update waits for the next sleep.

Core and Guard changes go this way too; S4's hot swap is only for Mind, Spine, IO and VE.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from pathlib import Path

RESTART = 75  # the daemon's exit code for "start me again" (launchd: KeepAlive when the exit is not 0)


def folder(data_dir: Path) -> Path:
    return Path(data_dir) / "updates"


def pending(data_dir: Path) -> dict | None:
    path = folder(data_dir) / "pending.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True,
                          timeout=60).stdout.strip()


def stage(root: Path, data_dir: Path, commit: str, what: str, suite: str, clock=time.time) -> dict:
    base = git(root, "rev-parse", "HEAD")
    full = git(root, "rev-parse", "--verify", commit + "^{commit}")
    subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", base, full], check=True, timeout=60)
    record = {"base": base, "commit": full, "what": what, "suite": suite, "staged": clock()}
    folder(data_dir).mkdir(parents=True, exist_ok=True)
    tmp = folder(data_dir) / "pending.tmp"
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1))
    tmp.replace(folder(data_dir) / "pending.json")
    return record


def why_not(data_dir: Path, conversation: Path, vms_alive, model_busy) -> str | None:
    """The first restart rule that does not hold, or None when the update may go in."""
    try:
        with sqlite3.connect(f"file:{conversation}?mode=ro", uri=True) as db:
            row = db.execute("SELECT role FROM messages ORDER BY id DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        row = None
    if row is not None and row[0] != "assistant":
        return "someone waits for her answer"
    if vms_alive():
        return "a VM runs"
    if model_busy():
        return "the model is busy"
    return None


def apply(root: Path, data_dir: Path, clock=time.time) -> dict:
    """Fast-forward the checkout to the pending commit; the record of what was done. Raises when it cannot."""
    record = pending(data_dir)
    if record is None:
        raise RuntimeError("nothing pending")
    if git(root, "rev-parse", "HEAD") != record["base"]:
        raise RuntimeError("the checkout moved since the update was staged")
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("the checkout has changes of its own")
    git(root, "merge", "--ff-only", record["commit"])
    done = dict(record, applied=clock())
    applied = folder(data_dir) / "applied"
    applied.mkdir(parents=True, exist_ok=True)
    (applied / f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(clock()))}.json").write_text(
        json.dumps(done, ensure_ascii=False, indent=1))
    (folder(data_dir) / "pending.json").unlink(missing_ok=True)
    return done
