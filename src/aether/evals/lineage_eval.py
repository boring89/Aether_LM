"""M25: are children their own Aethers, and does selection from outside improve a temperament?

**A. Birth.** A parent Aether with a memory gets children. Checked for each:
its own id, the parent's memory, a life log that verifies, a birth certificate
signed by the parent; and that a forged parentage and an altered genome are noticed.

**B. Selection.** Generations of six children each. Every genome lives three
simulated 3-day lives (seeds 1–3); the fittest of parent and children becomes the
next parent (a parent that no child beats stays). The line is then compared with
its ancestor on five lives nobody was selected on (seeds 11–15).

- from a *sluggish* ancestor (slow to reflect, slow to sleep, slow to tire);
- from the default temperament.

**C. Control: selecting on felt mood.** The same from the default, but choosing
the child that *felt* best. This is what must not be done: it shows which way
the needs drift when the creature's own comfort is the measure.

    PYTHONPATH=src .venv/bin/python -m aether.evals.lineage_eval
"""

from __future__ import annotations

import json
import random
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

TRAIN, HELD_OUT = (1, 2, 3), (11, 12, 13, 14, 15)
GENERATIONS, CHILDREN = 4, 6


def make_parent(data: Path, genome: dict | None = None) -> str:
    from aether.app.application import Application
    from aether.lineage import genome as genomes
    from aether.lineage.fitness import Offline
    from aether.security import Budgets

    (data.parent / "ws").mkdir(parents=True, exist_ok=True)
    if genome is not None:
        genomes.save(data, genome)
    with Application(Offline(), workspace=data.parent / "ws", data_dir=data, body=None, vectors=False,
                     budgets=Budgets(()), perception=False) as app:
        app.memory.store.store("The user's cat is called Miso.", kind="fact")
        return app.identity.keys.id


def birth(work: Path) -> dict:
    from aether.components.memory.longterm import MemoryStore
    from aether.identity.keys import KeyPair
    from aether.identity.lifelog import LifeLog
    from aether.lineage import spawn, verify_birth

    parent = work / "parent" / "data"
    parent_id = make_parent(parent)
    rows = []
    for i in range(3):
        target = work / f"child{i}" / "data"
        target.parent.mkdir()
        born = spawn(parent, target, rng=random.Random(i))
        store = MemoryStore(target / "memory.db")
        try:
            inherited = any("Miso" in hit.text for hit in store.search("cat", limit=3))
        finally:
            store.close()
        rows.append({"own_id": born["id"] != parent_id, "inherited_memory": inherited,
                     "birth_verified": verify_birth(target)[0], "mutations": len(born["mutations"])})
    victim = work / "child0" / "data" / "identity" / "lifelog.jsonl"
    stranger = KeyPair(work / "stranger")
    wrong_parent = not verify_birth(work / "child0" / "data", stranger.public)[0]
    stranger.signer.close()
    lines = victim.read_text().splitlines()
    genesis = json.loads(lines[0])
    genesis["data"]["genome"]["dreams_per_sleep"] = 5
    victim.write_text("\n".join([json.dumps(genesis), *lines[1:]]) + "\n")
    altered = not verify_birth(work / "child0" / "data")[0]
    keys = KeyPair(parent / "identity")
    log = LifeLog(parent / "identity" / "lifelog.jsonl", keys)
    result = {"children": rows, "wrong_parent_noticed": wrong_parent, "altered_genome_noticed": altered,
              "parent_log": log.verify()[1], "births_in_parent_log": sum(e["kind"] == "offspring" for e in log.entries)}
    keys.signer.close()
    return result


def select(work: Path, name: str, start: dict, by: str = "fitness") -> dict:
    from aether.lineage import genome as genomes
    from aether.lineage import score, spawn

    parent = work / name / "g0" / "data"
    make_parent(parent, start)
    current = {"dir": parent, "genome": genomes.load(parent), "score": score(genomes.load(parent), TRAIN)}
    history = [{"generation": 0, by: current["score"][by], "kept": "ancestor"}]
    for generation in range(1, GENERATIONS + 1):
        best = current
        for i in range(CHILDREN):
            target = work / name / f"g{generation}c{i}" / "data"
            target.parent.mkdir(parents=True)
            born = spawn(current["dir"], target, rng=random.Random(generation * 100 + i),
                          limit=GENERATIONS * CHILDREN)  # a parent no child beats breeds again
            result = score(born["genome"], TRAIN)
            if result[by] > best["score"][by]:
                best = {"dir": target, "genome": born["genome"], "score": result}
        history.append({"generation": generation, by: best["score"][by],
                        "kept": "a child" if best is not current else "the parent"})
        current = best
    before, after = score(start, HELD_OUT), score(current["genome"], HELD_OUT)
    from aether.lineage import lineage
    return {"selected_on": by, "history": history, "start": genomes.clean(start), "final": current["genome"],
            "changes": genomes.differences(genomes.clean(start), current["genome"]),
            "final_generation": lineage(current["dir"])["generation"],
            "held_out": {"ancestor": {"fitness": before["fitness"], "felt": before["felt"]},
                         "descendant": {"fitness": after["fitness"], "felt": after["felt"]}}}


def main() -> None:
    from aether.config.settings import DATA_DIR
    from aether.lineage import genome as genomes

    sluggish = {**genomes.default(), "idle_before_reflecting": 7200.0, "idle_before_sleep": 4 * 3600.0,
                "rest_halflife_h": 36.0}
    work = Path(tempfile.mkdtemp(prefix="aether-lineage-eval-"))
    results = {}
    try:
        results["birth"] = b = birth(work)
        print(f"birth: {sum(all(r[k] for k in ('own_id', 'inherited_memory', 'birth_verified')) for r in b['children'])}"
              f"/{len(b['children'])} children sound; wrong parent noticed {b['wrong_parent_noticed']}; "
              f"altered genome noticed {b['altered_genome_noticed']}; parent log: {b['parent_log']}")
        for name, start, by in (("sluggish", sluggish, "fitness"), ("default", genomes.default(), "fitness"),
                                ("felt-mood control", genomes.default(), "felt")):
            started = time.monotonic()
            results[name] = r = select(work, name.replace(" ", "-"), start, by)
            h = r["held_out"]
            print(f"{name}: selected on {by}: {[row[by] for row in r['history']]}; held out: fitness "
                  f"{h['ancestor']['fitness']} -> {h['descendant']['fitness']}, felt {h['ancestor']['felt']} -> "
                  f"{h['descendant']['felt']} ({time.monotonic() - started:.0f}s)")
            for trait, (old, new) in r["changes"].items():
                print(f"    {trait}: {old} -> {new}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out = DATA_DIR / "evals" / f"lineage-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
