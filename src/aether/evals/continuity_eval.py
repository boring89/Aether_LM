"""M20: is Aether one continuous being through everything that can happen to it?

One Aether lives through the following stages. A fast stand-in model is used for its replies; the
real one is tested in M14.

1. **born** on machine A, thinking with model "Qwen";
2. **lives**: is told facts, is corrected, and learns from it;
3. **new model**: wakes with model "Llama" instead;
4. **new machine**: exported, then restored on machine B;
5. **replicated** 3-of-5 to nodes;
6. **disaster**: machine B's data directory is destroyed, and two nodes are lost;
7. **recovered** from the three nodes that are left, on machine C;
8. **damage**: its memory database is corrupted, and it is repaired at start.

After every stage the same invariants are checked:
- the same id;
- every fact it was told can still be found;
- what it learned is still there;
- the same values;
- a valid life log that extends the previous stage's, never rewriting it.

    PYTHONPATH=src .venv/bin/python -m aether.evals.continuity_eval
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from aether.config.settings import DATA_DIR

FACTS = ["my cat is called Mochi", "my sister lives in Tainan", "the garden budget is 12000 dollars",
         "I am allergic to peanuts", "our wedding anniversary is on 3 May"]
QUERIES = {"Mochi": "what is my cat called", "Tainan": "where does my sister live",
           "12000": "garden budget", "peanuts": "what am I allergic to", "3 May": "wedding anniversary"}


def models():
    from aether.components.lm.base import ModelReply

    class Qwen:
        def chat(self, messages, tools=None):
            return ModelReply("Here is the file content summary.")

    class Llama(Qwen):
        pass
    return Qwen, Llama


def fingerprint(machine):
    return lambda: {"machine": machine, "host": machine.lower(), "os": "Darwin"}


def application(model, data, ws, machine, nodes=None):
    from aether.app.application import Application
    from aether.identity import Identity
    Identity.__init__.__kwdefaults__["fingerprint"] = fingerprint(machine)  # which "machine" this is
    return Application(model, workspace=ws, data_dir=data, perception=False, body=None, vectors=False,
                       nodes=nodes, nodes_k=3)


def observe(app, before_log: list | None) -> dict:
    store = app.memory.store
    found = {}
    for word, query in QUERIES.items():
        found[word] = any(word in r.text for r in store.search(query, limit=5))
    ok, message = app.identity.log.verify()
    log = [e["hash"] for e in app.identity.log.entries]
    me = app.identity.self_model()
    return {
        "id": app.identity.keys.id, "facts_found": sum(found.values()), "facts": len(QUERIES),
        "learned": app.mind.value.experience if app.mind and app.mind.value else 0,
        "values": me["values"], "model": me["embodiment"]["model"], "machine": me["embodiment"]["machine"],
        "models_so_far": me["models_so_far"], "machines_so_far": me["machines_so_far"],
        "life_log_valid": ok, "life_log_entries": len(log),
        "extends_previous": before_log is None or log[:len(before_log)] == before_log, "_log": log,
    }


def main() -> int:
    from aether.distributed import recover
    from aether.identity.migrate import export, restore

    Qwen, Llama = models()
    root = Path(tempfile.mkdtemp(prefix="aether-life-"))
    stages, previous = [], None

    def record(name, app):
        nonlocal previous
        row = observe(app, previous)
        previous = row.pop("_log")
        row["stage"] = name
        stages.append(row)
        print(f"  {name:<12} id={row['id'][-6:]} facts {row['facts_found']}/{row['facts']} "
              f"learned {row['learned']} model={row['model']} machine={row['machine']} "
              f"log={'ok' if row['life_log_valid'] else 'BAD'}/{row['life_log_entries']} "
              f"extends={row['extends_previous']}", flush=True)

    try:
        ws = root / "workspace"
        ws.mkdir()
        nodes = [root / f"node{i}" for i in range(5)]
        for node in nodes:
            node.mkdir()

        # 1-2: born on machine A, lives and learns
        a = root / "machine-A"
        app = application(Qwen(), a, ws, "MacA", nodes)
        with app:
            record("born", app)
            for fact in FACTS:
                app.chat(f"remember that {fact}", timeout=20)
            for _ in range(6):  # a correction after each file summary: it learns summaries are wanted
                app.chat("open notes.txt", timeout=20)
                app.chat("no, that's wrong, I wanted a summary", timeout=20)
            record("lived", app)

        # 3: a new model
        app = application(Llama(), a, ws, "MacA", nodes)
        with app:
            record("new model", app)

        # 4: a new machine
        export(a, root / "aether.tar.gz", app.identity.keys)
        b = root / "machine-B"
        restore(root / "aether.tar.gz", b)
        app = application(Llama(), b, ws, "MacB", nodes)
        with app:
            record("new machine", app)
            # 5: replicated across the nodes
            app.replicator.replicate()
            record("replicated", app)

        # 6-7: disaster on B, two nodes lost; recovered on C from the remaining three
        shutil.rmtree(b)
        for node in nodes[:2]:
            shutil.rmtree(node)
        c = root / "machine-C"
        recover(nodes[2:], c)
        app = application(Llama(), c, ws, "MacC", nodes[2:])
        with app:
            app.maintenance.snapshot("before damage")
            record("recovered", app)
        app.memory.store.close()

        # 8: the memory database is corrupted; repaired at the next start
        path = c / "memory.db"
        raw = bytearray(path.read_bytes())
        raw[:100] = b"\0" * 100
        path.write_bytes(bytes(raw))
        app = application(Llama(), c, ws, "MacC", nodes[2:])
        with app:
            record("repaired", app)
            repaired = app.boot.get("repaired")

        first = stages[0]
        invariants = {
            "same_id_throughout": all(s["id"] == first["id"] for s in stages),
            "facts_kept_after_learning": all(s["facts_found"] == s["facts"] for s in stages[1:]),
            "learning_kept": all(s["learned"] >= stages[1]["learned"] > 0 for s in stages[1:]),
            "same_values": all(s["values"] == first["values"] for s in stages),
            "life_log_valid": all(s["life_log_valid"] for s in stages),
            "history_only_grows": all(s["extends_previous"] for s in stages),
            "knows_its_past": stages[-1]["models_so_far"] == ["Llama", "Qwen"] and stages[-1]["machines_so_far"] == 3,
        }
        # The recovered life log is the replicated one: it must be a prefix-extension of the log as it was
        # when replicated, not of the destroyed machine's later entries.
        print(json.dumps(invariants, indent=1))
        out = DATA_DIR / "evals" / f"continuity-{datetime.now():%Y%m%d-%H%M%S}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"invariants": invariants, "stages": stages, "repaired_at_start": repaired},
                                  indent=2))
        print(f"-> {out}")
        return 0 if all(invariants.values()) else 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
