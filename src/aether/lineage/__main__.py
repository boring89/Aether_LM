"""Aether's family (M25). Stop Aether before spawning or adopting: these write to its life log.

    python -m aether.lineage show                      who this Aether is in its family, and its genome
    python -m aether.lineage spawn <empty dir>         a child: own key, inherited memory, mutated genome
    python -m aether.lineage verify <child dir>        check a child's life log and birth certificate
    python -m aether.lineage score [<dir>]             let a genome live simulated days and score it
    python -m aether.lineage adopt <child dir>         take a child's genome as this Aether's own

To wake a child: AETHER_DATA_DIR=<child dir> python -m aether.main
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def running(data: Path) -> bool:
    try:
        pid = int((data / "aether.pid").read_text().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def main(argv: list[str]) -> int:
    from aether.config.settings import DATA_DIR
    from . import adopt, genome, lineage, score, spawn, verify_birth

    command = argv[0] if argv else ""
    if command == "show":
        print(json.dumps(lineage(DATA_DIR), indent=1))
        return 0
    if command in ("spawn", "adopt") and running(DATA_DIR):
        print("Aether is running (aether.pid); stop it first: this writes to its life log")
        return 1
    if command == "spawn" and len(argv) == 2:
        child = spawn(DATA_DIR, Path(argv[1]))
        print(f"born: {child['id']} (generation {child['generation']}) in {child['path']}")
        for trait, (old, new) in child["mutations"].items():
            print(f"  {trait}: {old} -> {new}")
        return 0
    if command == "verify" and len(argv) == 2:
        ok, message = verify_birth(Path(argv[1]))
        print(("ok: " if ok else "NOT VALID: ") + message)
        return 0 if ok else 1
    if command == "score":
        data = Path(argv[1]) if len(argv) > 1 else DATA_DIR
        result = score(genome.load(data))
        print(f"fitness {result['fitness']} over {len(result['lives'])} simulated lives")
        for one in result["lives"]:
            print(f"  seed {one['seed']}: {one['fitness']}  {one['parts']}")
        return 0
    if command == "adopt" and len(argv) == 2:
        ok, message = verify_birth(Path(argv[1]))
        if not ok:
            print(f"not adopting: {message}")
            return 1
        after = adopt(DATA_DIR, genome.load(Path(argv[1])), source=lineage(Path(argv[1]))["id"])
        print(f"adopted: {after}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
