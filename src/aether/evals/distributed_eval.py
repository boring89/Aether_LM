"""M19: does losing nodes end Aether?

An Aether with a life behind it is built first. It has:
- 2,000 memories;
- a learned value model;
- a signed life log;
- a conversation.

Its state is replicated 3-of-5 to five node directories. Then every way of losing nodes is tried:
- 0, 1 or 2 nodes lost, which must recover;
- 3 lost, which must not;
- 1 node lost plus 1 damaged shard;
- 1 node lost plus a forged manifest.

After each recovery, the restored Aether is opened. The checks are its id, its memory count, a memory search, the learned model and whether the life log verifies.

It is compared with the plain alternative: a full copy on every node. Reported:
- storage, as a multiple of the state;
- what a thief holding one node, or two nodes, can read.

    PYTHONPATH=src .venv/bin/python -m aether.evals.distributed_eval
"""

from __future__ import annotations

import itertools
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from aether.config.settings import DATA_DIR


def build(root: Path):
    from aether.components.memory import MemoryStore
    from aether.identity import Identity
    from aether.mind.learning import ValueModel

    data = root / "data"
    identity = Identity(data / "identity", model_name=lambda: "Qwen3.5-9B",
                        fingerprint=lambda: {"machine": "Mac14,9", "host": "h", "os": "Darwin"})
    store = MemoryStore(data / "memory.db")
    for i in range(2000):
        store.store(f"Day {i // 20}: note {i} about the garden project, budget {i * 7} and Mochi the cat.",
                    kind="fact" if i % 10 == 0 else "episode")
    store.store("The safe word for the family is Bluebird-47.", kind="fact", importance=0.9)
    store.close()
    value = ValueModel(data / "mind" / "value.json")
    for _ in range(50):
        value.learn("open notes.txt", "expert:files", -1.0)
    value.save()
    for i in range(30):
        identity.log.append("note", {"i": i})
    return data, identity


def open_restored(target: Path, expected_id: str) -> dict:
    from aether.components.memory import MemoryStore
    from aether.identity import KeyPair, LifeLog
    from aether.mind.learning import ValueModel
    keys = KeyPair(target / "identity")
    store = MemoryStore(target / "memory.db")
    try:
        hits = [h.text for h in store.search("family safe word", limit=3)]
        return {"same_id": keys.id == expected_id, "memories": store.stats()["total"],
                "found_safe_word": any("Bluebird-47" in h for h in hits),
                "value_experience": ValueModel(target / "mind" / "value.json").experience,
                "life_log": LifeLog(target / "identity" / "lifelog.jsonl", keys).verify()[0]}
    finally:
        store.close()
        keys.signer.close()


def main() -> int:
    from aether.distributed import Replicator, recover
    from aether.maintenance import StateKeeper

    root = Path(tempfile.mkdtemp(prefix="aether-dist-"))
    try:
        data, identity = build(root)
        keeper = StateKeeper(data)
        nodes = [root / f"node{i}" for i in range(5)]
        for node in nodes:
            node.mkdir()
        replicator = Replicator(data, identity.keys, nodes, k=3,
                                snapshot=lambda: keeper.root / keeper.snapshot("replica")["name"])
        started = time.monotonic()
        report = replicator.replicate()
        report["seconds"] = round(time.monotonic() - started, 2)
        state_bytes = sum(p.stat().st_size for p in keeper.snapshots()[-1].rglob("*") if p.is_file())
        print(f"replicated: {report}", flush=True)

        def attempt(label, alive, damage=None):
            target = root / f"restored-{label}"
            started = time.monotonic()
            try:
                result = recover(alive, target, identity.keys.id, identity.keys.signer)
                check = open_restored(target, identity.keys.id)
                ok = all([check["same_id"], check["memories"] == 2001, check["found_safe_word"],
                          check["value_experience"] == 50, check["life_log"]])
                row = {"case": label, "recovered": ok, **check, "used_nodes": result["used_nodes"]}
            except Exception as exc:
                row = {"case": label, "recovered": False, "error": f"{type(exc).__name__}: {exc}"[:120]}
            row["seconds"] = round(time.monotonic() - started, 2)
            shutil.rmtree(target, ignore_errors=True)
            return row

        rows = []
        for lost_count in (0, 1, 2, 3):
            for lost in itertools.combinations(range(5), lost_count):
                alive = [n for i, n in enumerate(nodes) if i not in lost]
                rows.append(attempt(f"lost {list(lost)}", alive))
        # damage and forgery on top of a lost node
        shard = next(nodes[1].rglob("shard.bin"))
        good = shard.read_bytes()
        shard.write_bytes(bytes(b ^ 0xFF for b in good[:64]) + good[64:])
        rows.append(attempt("lost [0] + damaged shard on 1", nodes[1:]))
        shard.write_bytes(good)
        manifest = next(nodes[2].rglob("manifest.json"))
        original = manifest.read_text()
        signed = json.loads(original)
        signed["manifest"]["sealed_length"] += 1
        manifest.write_text(json.dumps(signed))
        rows.append(attempt("lost [0] + forged manifest on 2", nodes[1:]))
        manifest.write_text(original)

        def readable(chosen):
            blob = b"".join(p.read_bytes() for n in chosen for p in n.rglob("*") if p.is_file())
            return {"safe_word": b"Bluebird-47" in blob,
                    "private_key": json.loads((data / "identity" / "key.json").read_text())["private"].encode() in blob}

        exposure = {"one node": readable(nodes[:1]), "two nodes": readable(nodes[:2])}
        by_loss = {}
        for row in rows[:-2]:
            lost = len(json.loads(row["case"].split("lost ")[1]))
            entry = by_loss.setdefault(lost, [0, 0])
            entry[0] += row["recovered"]
            entry[1] += 1
        summary = {
            "k_of_n": "3 of 5",
            "recovered_by_nodes_lost": {f"{lost} lost": f"{ok}/{total}" for lost, (ok, total) in by_loss.items()},
            "with_damage_or_forgery": {r["case"]: r["recovered"] for r in rows[-2:]},
            "storage_multiple": round(report["stored_bytes"] / report["bundle_bytes"], 2),
            "full_copies_storage_multiple": 5.0,
            "state_mb": round(state_bytes / 2**20, 2), "bundle_mb": round(report["bundle_bytes"] / 2**20, 2),
            "replicate_seconds": report["seconds"],
            "recover_seconds": round(sum(r["seconds"] for r in rows if r["recovered"]) /
                                     max(1, sum(r["recovered"] for r in rows)), 2),
            "thief_with": exposure,
            "full_copies_thief_with_one_node": {"safe_word": True, "private_key": True},
        }
        print(json.dumps(summary, indent=1), flush=True)
        out = DATA_DIR / "evals" / f"distributed-{datetime.now():%Y%m%d-%H%M%S}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"summary": summary, "rows": rows, "replicate": report}, indent=2))
        print(f"-> {out}")
    finally:
        identity.keys.signer.close()
        shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
