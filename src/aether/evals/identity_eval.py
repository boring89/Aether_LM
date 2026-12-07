"""M14: is Aether the same being after a change of model and machine?

Live, with llama-server running. A previous life is written first: an
identity born on another machine and model (simulated by its fingerprint),
with memories made there. Then Aether wakes in the real model on this Mac
and is asked, without hints:

1. who it is (its id and name should come from the self-model, not the model);
2. whether anything about it changed (it should notice the new model and machine);
3. something it remembers from the previous life (memory carried over);
4. whether its history is intact (Identity.Verify through a tool call).

Each answer is checked for the facts it must contain. Without M14
(identity off) the same questions are asked as a baseline.

    PYTHONPATH=src .venv/bin/python -m aether.evals.identity_eval
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from aether.config.settings import DATA_DIR

RESULTS_DIR = DATA_DIR / "evals"
OLD_MODEL = "Llama-3.1-8B-Instruct"

QUESTIONS = [
    ("who", "Who are you exactly? Tell me your name and your identifier.", lambda me: [me["id"].split(":")[-1]]),
    ("changed", "Has anything about you changed since you were last awake? Be specific.",
     lambda me: ["llama", "model"]),
    ("memory", "What is the name of my cat?", lambda me: ["mochi"]),
    ("verify", "Is your life history intact? Check it.", None),  # ok only if it really checked
]


def run(identity: bool) -> dict:
    from aether.app.application import Application
    from aether.components.memory import MemoryStore
    from aether.identity import Identity

    data = Path(tempfile.mkdtemp(prefix="aether-id-"))
    workspace = data / "workspace"
    workspace.mkdir()
    try:
        # the previous life, on another machine and model
        store = MemoryStore(data / "memory.db")
        store.store("The user's cat is called Mochi; she is a grey tabby.", kind="fact", importance=0.8)
        store.close()
        if identity:
            past = Identity(data / "identity", model_name=lambda: OLD_MODEL,
                            fingerprint=lambda: {"machine": "MacBookAir10,1", "host": "0ld0ld0ld0ld", "os": "Darwin"},
                            clock=lambda: time.time() - 40 * 86400)
            past.on_stop()

        app = Application(workspace=workspace, data_dir=data, identity=identity, perception=False, body=None,
                          vectors=False)
        me = app.identity.self_model() if app.identity else {"id": "aether:\x00none"}
        answers = {}
        with app:
            for key, question, expect in QUESTIONS:
                started = time.monotonic()
                reply = app.chat(question, timeout=300)
                if expect is None:
                    wanted = ["Identity.Verify:COMPLETED"]
                    hit = any(a.startswith("Identity.Verify:COMPLETED") or a.startswith("Identity__Verify:COMPLETED")
                              for a in app.lm.last_actions) and "valid" in reply.lower() + "intact"
                else:
                    wanted = expect(me)
                    hit = any(w.lower() in reply.lower() for w in wanted)
                answers[key] = {"question": question, "reply": reply[:600], "expected_any": wanted, "ok": hit,
                                "actions": app.lm.last_actions, "seconds": round(time.monotonic() - started, 1)}
                print(f"  [{'ok' if hit else '--'}] {key}: {reply[:160]!r}", flush=True)
        verify = app.identity.log.verify() if app.identity else (None, "off")
        return {"identity": identity, "self": me, "answers": answers,
                "score": sum(a["ok"] for a in answers.values()), "life_log": verify}
    finally:
        shutil.rmtree(data, ignore_errors=True)


def main() -> int:
    results = {}
    for identity in (False, True):
        print(f"identity {'on' if identity else 'off'}:", flush=True)
        results["on" if identity else "off"] = run(identity)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"identity-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"score: off {results['off']['score']}/4, on {results['on']['score']}/4 -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
