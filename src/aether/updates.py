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
import threading
import time
from pathlib import Path

LOCK = threading.RLock()  # M43 S4: the sleep step and the minute check never apply at the same time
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


def mark_running(root: Path, data_dir: Path, commit: str | None = None) -> str:
    """12-18: the commit the daemon runs, written at its start and after a hot update. HEAD alone cannot say: a
    commit made in the live checkout is on disk but not running, and staging it gave an empty diff, which the hot
    path took for 'nothing that runs' (the hybrid search, 09:49)."""
    commit = commit or git(root, "rev-parse", "HEAD")
    folder(data_dir).mkdir(parents=True, exist_ok=True)
    tmp = folder(data_dir) / "running.tmp"
    tmp.write_text(json.dumps({"commit": commit}))
    tmp.replace(folder(data_dir) / "running.json")
    return commit


def running(data_dir: Path) -> str | None:
    try:
        return json.loads((folder(data_dir) / "running.json").read_text())["commit"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _is_ancestor(root: Path, a: str, b: str) -> bool:
    return subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", a, b],
                          timeout=60).returncode == 0


def stage(root: Path, data_dir: Path, commit: str, what: str, suite: str, clock=time.time) -> dict:
    head = git(root, "rev-parse", "HEAD")
    run = running(data_dir)
    base = run if run and _is_ancestor(root, run, head) else head  # what runs, not merely what is on disk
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
    with LOCK:
        return _apply(root, data_dir, clock)


def _apply(root: Path, data_dir: Path, clock=time.time) -> dict:
    record = pending(data_dir)
    if record is None:
        raise RuntimeError("nothing pending")
    head = git(root, "rev-parse", "HEAD")
    if _is_ancestor(root, record["commit"], head):
        pass  # 12-18: already on disk (committed in the live checkout); only the restart or the swap is owed
    elif head != record["base"] and not (_is_ancestor(root, record["base"], head)
                                         and _is_ancestor(root, head, record["commit"])):
        raise RuntimeError("the checkout moved since the update was staged")
    elif git(root, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("the checkout has changes of its own")
    else:
        git(root, "merge", "--ff-only", record["commit"])
    done = dict(record, applied=clock())
    applied = folder(data_dir) / "applied"
    applied.mkdir(parents=True, exist_ok=True)
    (applied / f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(clock()))}.json").write_text(
        json.dumps(done, ensure_ascii=False, indent=1))
    (folder(data_dir) / "pending.json").unlink(missing_ok=True)
    return done


# ---------------------------------------------------------------------------------------------------------------
# M43 S4: an update that only touches swappable packages (or nothing that runs) goes in at once, without a restart
# ---------------------------------------------------------------------------------------------------------------

def changed_files(root: Path, base: str, commit: str) -> list[str]:
    return [f for f in git(root, "diff", "--name-only", base, commit).splitlines() if f]


def _module_of_file(path: str) -> str | None:
    """'src/aether/spine/planner.py' -> 'aether.spine.planner'; None for files the daemon does not load."""
    if not path.startswith("src/aether/"):
        return None
    parts = path[len("src/"):].split("/")
    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    elif parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]
    else:  # a data file of a package counts as the package
        parts = parts[:-1]
    return ".".join(parts)


def _holders(package: str) -> list[str]:
    """Loaded aether modules outside ``package`` that hold something of it (they would keep the old code)."""
    import inspect
    import sys
    out = []
    for name, module in list(sys.modules.items()):
        if module is None or not name.startswith("aether.") or name == package or name.startswith(package + "."):
            continue
        for value in list(vars(module).values()):
            owner = value.__name__ if inspect.ismodule(value) else getattr(value, "__module__", None)
            if isinstance(owner, str) and (owner == package or owner.startswith(package + ".")):
                out.append(name)
                break
    return out


def hot_plan(root: Path, record: dict, components) -> dict:
    """{"packages": [...], "swap": [component, ...]} when the update can go in now; else {"why_not": reason}."""
    from . import manifest
    from .core.hotswap import package_of, swappable
    packages = set()
    for path in changed_files(root, record["base"], record["commit"]):
        module = _module_of_file(path)
        if module is None or module == "aether":
            if module == "aether":
                return {"why_not": "it changes the aether package itself"}
            continue
        try:
            if not manifest.swappable(module):
                return {"why_not": f"{module} is {manifest.module_of(module)}, which is never swapped live"}
        except KeyError:
            return {"why_not": f"{module} is in no module of the manifest"}
        packages.add(package_of(module))
    swap = []
    for package in sorted(packages):
        running = [c for c in components if package_of(type(c).__module__) == package]
        if not running:
            return {"why_not": f"{package} has no component of its own (others use it)"}
        stuck = [c.name for c in running if not swappable(c)]
        if stuck:
            return {"why_not": f"{', '.join(stuck)} cannot be swapped live"}
        holders = _holders(package)
        if holders:
            return {"why_not": f"{package} is used by {', '.join(holders[:3])}"}
        swap += running
    return {"packages": sorted(packages), "swap": swap}


def _save_pending(data_dir: Path, record: dict) -> None:
    folder(data_dir).mkdir(parents=True, exist_ok=True)
    tmp = folder(data_dir) / "pending.tmp"
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1))
    tmp.replace(folder(data_dir) / "pending.json")


def apply_hot(root: Path, data_dir: Path, core, replaced=None, clock=time.time) -> dict | None:
    """Apply the pending update now if it can go in without a restart: fast-forward, reload the changed
    packages, swap their components. None when it must wait for her sleep (the reason is kept in the pending
    record, and asked only once). When a swap is refused after the checkout moved, the update is staged again as
    'on disk' (base = commit), so her next sleep only restarts."""
    with LOCK:
        return _apply_hot(root, data_dir, core, replaced, clock)


def _apply_hot(root: Path, data_dir: Path, core, replaced=None, clock=time.time) -> dict | None:
    from .core.hotswap import SwapRefused, reload_package, respawn
    record = pending(data_dir)
    if record is None or record.get("hot"):
        return None
    plan = hot_plan(root, record, core.components.all())
    if "why_not" in plan:
        _save_pending(data_dir, dict(record, hot=f"waits for sleep: {plan['why_not']}"[:300]))
        return None
    done = apply(root, data_dir, clock)
    swapped = []
    try:
        for package in plan["packages"]:
            reload_package(package)
        for old in plan["swap"]:
            new = respawn(old)
            core.replace(old, new)
            swapped.append(old.name)
            if replaced is not None:
                replaced(old, new)
    except (SwapRefused, Exception) as exc:  # noqa: BLE001 - the rest waits for a restart
        _save_pending(data_dir, {"base": done["commit"], "commit": done["commit"], "what": done["what"],
                                 "suite": done.get("suite", ""), "staged": clock(), "on_disk": True,
                                 "hot": f"waits for sleep: {exc}"[:300]})
        return dict(done, hot=False, swapped=swapped, refused=str(exc)[:300])
    mark_running(root, data_dir, done["commit"])
    return dict(done, hot=True, swapped=swapped)
