"""M43 S5: seed her body habits from the world commands she gave before S5 (the audit log's World.Act calls).

    .venv/bin/python scripts/seed_habits.py data/audit/audit.jsonl data/spine

Only commands from the Drives (hers) are counted. A gap of more than ten minutes starts a new visit, which starts
from "start". Existing counts in habits.json are replaced: run it once, before S5 goes live.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aether.spine.habits import START, Habits, key  # noqa: E402

GAP = 600.0


def main(audit: str, folder: str) -> None:
    habits, prev, last, n, visits = Habits(), START, 0.0, 0, 0
    for line in Path(audit).read_text().splitlines():
        if '"World.Act"' not in line:
            continue
        entry = json.loads(line)
        if entry.get("component") != "Drives" or entry.get("outcome") != "allow":
            continue
        params = json.loads(entry["params"])
        if entry["time"] - last > GAP:
            prev, visits = START, visits + 1
        last = entry["time"]
        habits.learn(prev, params["action"], params.get("target"))
        prev, n = key(params["action"], params.get("target")), n + 1
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "habits.json").write_text(json.dumps({"counts": habits.counts}, ensure_ascii=False, indent=1))
    print(f"{n} commands in {visits} visits; {len(habits.counts)} states")
    for state, after in sorted(habits.counts.items()):
        print(f"  after {state}: {dict(sorted(after.items(), key=lambda kv: -kv[1]))}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
