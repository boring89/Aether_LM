"""M18: can Aether run for weeks?

Weeks cannot be waited out in one night, so a life is compressed. A fast
stand-in model is used (the LLM is not what wears out). Aether gets 15 chat
messages a second for 5 minutes: about 4,500 exchanges. That is roughly
45 days of a heavy user at 100 messages a day. A third of the replies write
a file, and every message also goes through memory, the Mind, the journal
and the audit log.

In the middle, the model goes offline for 30 s.

Every 10 s the eval samples:
- resident memory, threads and open files;
- the conversation held in RAM;
- the audit log on disk, and the undo journal;
- the size of the data directory.

Two runs:
- **before M18**: the conversation is held whole in RAM, the audit log is never rotated and there is no upkeep;
- **M18**: the conversation in RAM is bounded, the audit log rotates and upkeep runs (journal pruning, database optimize).

Each run reports the growth per 1,000 exchanges and a projection to one year at
100 messages a day. It also reports how many messages sent during the outage
were answered after the model came back.

    PYTHONPATH=src .venv/bin/python -m aether.evals.longevity_eval
"""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from aether.config.settings import DATA_DIR

RATE, DURATION, OUTAGE = 15.0, 300.0, (120.0, 150.0)


class FastModel:
    """Answers at once; a third of the time it writes a file first."""

    def __init__(self):
        self.offline = threading.Event()
        self.rng = random.Random(3)
        self.n = 0

    def chat(self, messages, tools=None):
        from aether.components.lm.base import ModelError, ModelReply, ToolCall
        if self.offline.is_set():
            raise ModelError("llama-server is restarting")
        self.n += 1
        if messages[-1]["role"] == "tool" or not tools:
            return ModelReply(f"Done. Noted item {self.n}. " + "detail " * 20)
        if self.rng.random() < 0.33 and any(t["function"]["name"] == "FileSystem__WriteFile" for t in tools):
            args = {"path": f"notes/note-{self.n % 400}.txt", "content": f"note {self.n}\n" + "line\n" * 40}
            return ModelReply("", (ToolCall(f"c{self.n}", "FileSystem__WriteFile", args, json.dumps(args)),))
        return ModelReply(f"Answer {self.n}: " + "words " * 30)


def dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def run(m18: bool) -> dict:
    from aether.app.application import Application
    from aether.security import Budgets

    root = Path(tempfile.mkdtemp(prefix="aether-life-"))
    (root / "ws").mkdir()
    model = FastModel()
    app = Application(model, workspace=root / "ws", data_dir=root / "data", perception=False, body=None,
                      vectors=False, identity=False, budgets=Budgets(()))  # 15/s is far over chat budgets
    app.lm.tick_interval = 2.0
    app.lm.max_deferred = 10_000
    app.maintenance.check_every, app.maintenance.snapshot_every = 30.0, 120.0
    if m18:
        app.maintenance.upkeep_every = 30.0
        app.filesystem.journal.prune = (lambda prune: lambda: prune(max_entries=300))(app.filesystem.journal.prune)
        app.maintenance.upkeep_jobs["journal_pruned"] = app.filesystem.journal.prune
        app.security.audit.max_bytes = 2 * 2**20  # small, so rotation shows within minutes
    else:
        app.lm.memory.keep = 10**9
        app.security.audit.max_bytes = 10**12
        app.maintenance.upkeep_jobs = {}
    samples, sent, outage_sent = [], 0, []
    answered = []
    collector_stop = threading.Event()

    def collect():
        while not collector_stop.is_set():
            reply = app.ui.wait_reply(0.2)
            if reply is not None:
                answered.append(reply)
    collector = threading.Thread(target=collect, daemon=True)
    app.start()
    collector.start()
    start = time.monotonic()
    next_sample = start
    try:
        while (now := time.monotonic()) - start < DURATION:
            elapsed = now - start
            model.offline.set() if OUTAGE[0] <= elapsed < OUTAGE[1] else model.offline.clear()
            text = f"please note task {sent} for the project"
            app.ui.say(text)
            if OUTAGE[0] <= elapsed < OUTAGE[1]:
                outage_sent.append(text)
            sent += 1
            if now >= next_sample:
                audit = app.security.audit
                samples.append({
                    "t": round(elapsed, 1), "sent": sent, "rss_mb": app.maintenance.rss_mb(),
                    "threads": threading.active_count(), "fds": len(os.listdir("/dev/fd")),
                    "conversation_in_ram": len(app.lm.memory.messages),
                    "audit_mb": round(sum(p.stat().st_size for p in audit.path.parent.glob("audit*")) / 2**20, 2),
                    "audit_live_mb": round(audit.path.stat().st_size / 2**20, 2) if audit.path.exists() else 0,
                    "journal_entries": len(app.filesystem.journal._entries),
                    "data_mb": round(dir_size(root / "data") / 2**20, 1)})
                next_sample = now + 10
            time.sleep(max(0.0, 1 / RATE - (time.monotonic() - now)))
        time.sleep(8)  # let deferred messages drain
    finally:
        collector_stop.set()
        app.stop()
    late = [a for a in answered if a.startswith("(You asked")]
    first, last = samples[1], samples[-1]
    per_k = {k: round((last[k] - first[k]) / ((last["sent"] - first["sent"]) / 1000), 3)
             for k in ("rss_mb", "threads", "fds", "conversation_in_ram", "audit_live_mb", "audit_mb",
                       "journal_entries", "data_mb")}
    year = 365 * 100 / 1000  # thousands of messages in a year at 100 a day
    result = {"m18": m18, "sent": sent, "answers": len(answered), "outage_messages": len(outage_sent),
              "answered_after_outage": len(late), "growth_per_1000_messages": per_k,
              "projected_one_year": {k: round(last[k] + v * (year - last["sent"] / 1000), 1)
                                     for k, v in per_k.items()},
              "audit_verifies": app.security.audit.verify(), "samples": samples}
    shutil.rmtree(root, ignore_errors=True)
    return result


def main() -> int:
    results = {}
    for m18 in (False, True):
        name = "m18" if m18 else "before"
        print(f"{name}...", flush=True)
        results[name] = r = run(m18)
        print(f"  sent {r['sent']} answers {r['answers']} outage {r['outage_messages']} -> answered later "
              f"{r['answered_after_outage']}\n  per 1000: {r['growth_per_1000_messages']}\n"
              f"  one year: {r['projected_one_year']}  audit {r['audit_verifies']}", flush=True)
    out = DATA_DIR / "evals" / f"longevity-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
