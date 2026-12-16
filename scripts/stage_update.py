#!/usr/bin/env python3
"""Stage an update for Aether's next sleep (M43 S2).

    .venv/bin/python scripts/stage_update.py REF "what it changes"

REF must only add to the running checkout's HEAD (a fast-forward). The full suite runs at REF in a scratch
worktree first; only when it passes is ``data/updates/pending.json`` written. At her next sleep the daemon applies
it when the restart rules hold (aether.updates) and restarts in the new version.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aether import updates  # noqa: E402
from aether.config import settings  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    ref, what = argv[0], " ".join(argv[1:])
    commit = updates.git(ROOT, "rev-parse", "--verify", ref + "^{commit}")
    head = updates.git(ROOT, "rev-parse", "HEAD")
    if subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", head, commit]).returncode != 0:
        print(f"{ref} is not a fast-forward of the running checkout ({head[:10]})")
        return 1
    with tempfile.TemporaryDirectory(prefix="aether-stage-") as tmp:
        tree = Path(tmp) / "tree"
        updates.git(ROOT, "worktree", "add", "--detach", str(tree), commit)
        try:
            run = subprocess.run([str(ROOT / ".venv/bin/python"), "-m", "unittest", "discover", "-s", "tests"],
                                 cwd=tree, env=dict(os.environ, PYTHONPATH="src:tests"),
                                 capture_output=True, text=True, timeout=1800)
        finally:
            updates.git(ROOT, "worktree", "remove", "--force", str(tree))
    last = [line for line in run.stderr.splitlines() if line.strip()][-2:]
    if run.returncode != 0:
        print("the suite failed at", ref, "\n", run.stderr[-3000:])
        return 1
    record = updates.stage(ROOT, settings.DATA_DIR, commit, what, " ".join(last))
    print("staged for her next sleep:", record["commit"][:10], "-", record["suite"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
