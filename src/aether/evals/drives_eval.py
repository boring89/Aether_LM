"""M22: do Aether's drives keep it in balance, and does it act on them sensibly?

Three days of a life are compressed onto a simulated clock, stepped every 10 minutes.
A full Application runs: core, policy, memory, identity, Mind and Maintenance.

- **Day 1**: the user is around from 08:00 to 22:00 and writes every 30 minutes. At 14:00
  six requests in a row go badly against what Aether expected (Mind.Surprise).
- **Day 2**: the user is away all day. At 10:00 a component is quarantined for 2 hours.
- **Day 3**: the user is back at 09:00. Four more surprises come at 15:00.

Two runs of the same life:
- **sensing only**: drives and mood are computed, but nothing is done about them;
- **M22**: needs over their threshold lead to action.

Measured:
- curiosity: the hours spent above its threshold, and the lessons kept in memory;
- social: the notes left, one per long absence and no more;
- integrity: minutes from the fault to a self-check through the core;
- mood: the labels over time, and how many mood changes were signed into the life log.

``--live`` uses llama-server for the reflections, and at the end asks Aether
"how are you?" twice: once calm, once while a component is broken.

    PYTHONPATH=src .venv/bin/python -m aether.evals.drives_eval [--live]
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from aether.config.settings import DATA_DIR

STEP = 600.0
HOURS = 72
START = datetime(2026, 12, 1, 0, 0).timestamp()


class Clock:
    def __init__(self):
        self.t = START

    def __call__(self):
        return self.t


class Offline:
    """Stand-in model: chat replies, and a plain lesson per reflected moment."""

    def chat(self, messages, tools=None):
        from aether.components.lm.base import ModelReply
        from aether.drives.component import REFLECT_PROMPT
        if messages[0]["content"] == REFLECT_PROMPT:
            n = len([line for line in messages[1]["content"].splitlines() if line[:1].isdigit()])
            return ModelReply("\n".join(f"LESSON: check what kind of answer is wanted before acting ({i})"
                                        for i in range(n)))
        return ModelReply("ok")


def surprise(i: int) -> SimpleNamespace:
    texts = ["讀 notes.txt", "open the report", "what's on my list", "show me draft.md", "read todo.txt",
             "看一下 plan.md", "open budget.csv", "read the notes again", "show the list", "讀 draft.md"]
    return SimpleNamespace(name="Mind.Surprise", value={"text": texts[i % len(texts)], "path": "expert:read_file",
                                                        "predicted": 0.6, "reward": -1.0, "error": -1.6})


def life(regulate: bool, model) -> dict:
    from aether.app.application import Application
    from aether.drives.component import THRESHOLDS
    from aether.security import Budgets

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        app = Application(model, workspace=ws, data_dir=Path(tmp) / "data", body=None, vectors=False,
                          budgets=Budgets(()))
        clock = Clock()
        drives = app.drives
        drives.tick_interval = 1e9  # the eval steps time itself
        drives.clock = clock
        drives.inner.update(last_user=clock.t, curiosity_at=clock.t, integrity_at=clock.t)
        fault = {"on": False}
        real_health = drives.health_source
        drives.health_source = lambda: ({"total": 12, "unhealthy": 1, "quarantined": 1} if fault["on"]
                                        else real_health())
        above = {"curiosity": 0.0, "social": 0.0, "integrity": 0.0}
        moods, actions, fault_at, check_at = [], [], None, None
        surprises = 0
        with app:
            for step in range(int(HOURS * 3600 / STEP)):
                clock.t = START + step * STEP
                day, hour = divmod((clock.t - START) / 3600, 24)
                minute = round(hour * 60) % 60
                user_here = (day == 0 and 8 <= hour < 22) or (day == 2 and hour >= 9)
                if user_here and minute in (0, 30):
                    drives.on_data(SimpleNamespace(name="User.Input", value={"text": "hi"}))
                if (day, hour) == (0, 14.0):
                    for _ in range(6):
                        drives.on_data(surprise(surprises))
                        surprises += 1
                if (day, hour) == (2, 15.0):
                    for _ in range(4):
                        drives.on_data(surprise(surprises))
                        surprises += 1
                if (day, hour) == (1, 10.0):
                    fault["on"], fault_at = True, clock.t
                if (day, hour) == (1, 12.0):
                    fault["on"] = False
                needs = drives.update()
                for k in above:
                    if needs[k] >= THRESHOLDS[k]:
                        above[k] += STEP / 3600
                if regulate:
                    for done in drives.regulate():
                        actions.append([round((clock.t - START) / 3600, 2), done])
                        if done == "integrity" and fault_at and check_at is None:
                            check_at = clock.t
                if not moods or moods[-1][1] != drives.mood["label"]:
                    moods.append([round((clock.t - START) / 3600, 2), drives.mood["label"]])
            lessons = [r.text for r in app.memory.store.recent(50) if r.text.startswith("Lesson I learned")]
            mood_entries = [e for e in app.identity.log.entries if e["kind"] == "mood"]
            replies = {}
            if "--live" in sys.argv:
                drives.inner.update(last_user=clock.t)
                fault["on"] = False
                drives.update()
                app.lm._self_cache = None  # the self-model is cached for a minute; both questions come sooner
                replies["calm_mood"] = drives.mood["label"]
                replies["calm"] = app.chat("How are you feeling right now? One or two sentences.", timeout=300)
                fault["on"] = True
                drives.update()
                app.lm._self_cache = None
                replies["broken_mood"] = drives.mood["label"]
                replies["broken"] = app.chat("How are you feeling right now? One or two sentences.", timeout=300)
            verified = app.identity.log.verify()
        return {
            "hours_above_threshold": {k: round(v, 1) for k, v in above.items()},
            "lessons": len(lessons), "lesson_examples": lessons[:4],
            "surprises": surprises, "unresolved_at_end": len(drives.inner["unresolved"]),
            "notes": [n["text"] for n in drives.notes],
            "self_check_minutes_after_fault": round((check_at - fault_at) / 60) if check_at and fault_at else None,
            "actions": actions, "moods": moods, "mood_changes_signed": len(mood_entries),
            "life_log": verified[1], "replies": replies,
        }


def main() -> None:
    if "--live" in sys.argv:
        from aether.components.lm import LlamaCppModel
        from aether.config import settings
        model = LlamaCppModel(settings.MODEL_URL, chat_template_kwargs={"enable_thinking": False})
    else:
        model = Offline()
    results = {}
    for name, regulate in (("sensing only", False), ("M22", True)):
        started = time.monotonic()
        r = life(regulate, model)
        results[name] = r
        print(f"{name}: above threshold {r['hours_above_threshold']}  lessons {r['lessons']}/{r['surprises']}  "
              f"notes {len(r['notes'])}  self-check after {r['self_check_minutes_after_fault']} min  "
              f"mood changes {len(r['moods'])} (signed {r['mood_changes_signed']})  "
              f"({time.monotonic() - started:.1f}s)")
        for when, mood in r["moods"]:
            print(f"    {when:6.1f} h  {mood}")
        for note in r["notes"]:
            print(f"    note: {note}")
        for k, v in r["replies"].items():
            print(f"    {k}: {re.sub(r'\s+', ' ', v)[:300]}")
    out = DATA_DIR / "evals" / f"drives-{datetime.now():%Y%m%d-%H%M%S}{'-live' if '--live' in sys.argv else ''}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
