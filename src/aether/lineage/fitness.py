"""How well does a temperament live? (M25)

A genome is scored by letting an Aether with it live simulated days: a full
Application on a stepped clock, with a user who comes and goes, surprises in
bursts and a fault, all drawn from a seed.

**Fitness is measured from outside, never by how Aether feels.** If the score
were its own mood, selection would simply breed children that no longer miss
anyone and are never curious: needs bred away instead of answered. So the
score counts what a temperament *gets done*, and what it costs:

- ``learning``: surprises do not stay unresolved for long (1 = resolved at once);
- ``rested``: about one full sleep a day (memory tidied, surprises replayed, dreams);
- minus sleeps the user had to interrupt, hours spent overtired, and model calls (energy).
"""

from __future__ import annotations

import random
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from . import genome as genomes

STEP = 600.0
START = datetime(2026, 12, 1, 0, 0).timestamp()
TEXTS = ["讀 notes.txt", "open the report", "what's on my list", "show me draft.md", "read todo.txt",
         "看一下 plan.md", "open budget.csv", "read the notes again", "show the list", "讀 draft.md"]


class Offline:
    """Stand-in model for the inner prompts, counting its calls."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None):
        from ..components.lm.base import ModelReply
        from ..drives.component import REFLECT_PROMPT
        from ..drives.sleep import DREAM_PROMPT
        self.calls += 1
        system = messages[0]["content"]
        if system == REFLECT_PROMPT:
            n = len([line for line in messages[1]["content"].splitlines() if line[:1].isdigit()])
            return ModelReply("\n".join(f"LESSON: check what kind of answer is wanted before acting ({self.calls}.{i})"
                                        for i in range(n)))
        if system == DREAM_PROMPT:
            return ModelReply(f"DREAM: The notes and the list changed places.\nINSIGHT: Lists and notes are asked "
                              f"for in the same words ({self.calls}).")
        if system.startswith("You are Aether, deciding what to get better at"):
            return ModelReply(f"GOAL: Ask which kind of answer is wanted when a request is short ({self.calls}).\n"
                              "WHY: The lessons repeat it.\nSTEP: TASK Collect the short requests I misread.")
        if system.startswith("You are Aether, working on a goal"):
            return ModelReply("DONE: I have the pattern.")
        return ModelReply("ok")


class Counting:
    def __init__(self, model):
        self.model, self.calls = model, 0

    def chat(self, messages, tools=None):
        self.calls += 1
        return self.model.chat(messages, tools)

    def __getattr__(self, name):
        return getattr(self.model, name)


def schedule(seed: int, hours: int) -> dict:
    """What the world does to Aether in this life, per step index."""
    rng = random.Random(seed)
    steps = int(hours * 3600 / STEP)
    per_day = int(86400 / STEP)
    user, surprises = set(), {}
    for day in range(hours // 24):
        if rng.random() < 0.25:
            continue  # the user is away all day
        start, end = rng.uniform(7, 10), rng.uniform(19, 23)
        for i in range(per_day):
            hour = i * STEP / 3600
            if start <= hour < end and rng.random() < 0.2:
                user.add(day * per_day + i)
        for _ in range(rng.randint(1, 2)):
            at = day * per_day + int(rng.uniform(start, end) * 3600 / STEP)
            surprises[at] = surprises.get(at, 0) + rng.randint(3, 6)
            user.add(at)  # a surprise is something that happened in a conversation
    fault = rng.randrange(per_day, max(per_day + 1, steps - per_day))
    return {"steps": steps, "user": user, "surprises": surprises, "fault": (fault, fault + int(7200 / STEP))}


def life(genome: dict, seed: int, model=None, hours: int = 72) -> dict:
    from ..app.application import Application
    from ..security import Budgets

    model = Counting(model or Offline())
    world = schedule(seed, hours)
    clock = SimpleNamespace(t=START)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        genomes.save(Path(tmp) / "data", genome)
        app = Application(model, workspace=ws, data_dir=Path(tmp) / "data", body=None, vectors=False,
                          budgets=Budgets(()), perception=False)
        drives = app.drives
        drives.tick_interval = 1e9  # the life is stepped here
        drives.clock = lambda: clock.t
        drives.rng = random.Random(seed)
        drives.inner.update(last_user=clock.t, curiosity_at=clock.t, integrity_at=clock.t, awake_since=clock.t)
        real_health, sick = drives.health_source, {"on": False}
        drives.health_source = lambda: ({"total": 12, "unhealthy": 1, "quarantined": 1} if sick["on"]
                                        else real_health())
        unresolved_hours = tired_hours = valence = 0.0
        total_surprises = 0
        with app:
            for step in range(world["steps"]):
                clock.t = START + step * STEP
                sick["on"] = world["fault"][0] <= step < world["fault"][1]
                if step in world["user"]:
                    drives.on_data(SimpleNamespace(name="User.Input", value={"text": "hi"}))
                for _ in range(world["surprises"].get(step, 0)):
                    text = TEXTS[total_surprises % len(TEXTS)]
                    drives.on_data(SimpleNamespace(name="Mind.Surprise", value={
                        "text": text, "path": "expert:read_file", "predicted": 0.6, "reward": -1.0, "error": -1.6}))
                    total_surprises += 1
                needs = drives.update()
                drives.regulate()
                unresolved_hours += len(drives.inner["unresolved"]) * STEP / 3600
                valence += drives.mood["valence"]
                if needs["rest"] >= 0.7 and not drives.asleep():
                    tired_hours += STEP / 3600
            sleeps = [e["data"] for e in app.identity.log.entries if e["kind"] == "sleep"]
            goals = sum(1 for e in app.identity.log.entries if e["kind"] == "goal_set")
            lessons = drives.inner["lessons"]
            notes = len(drives.notes)
    days = hours / 24
    full = sum(1 for s in sleeps if not s["interrupted"])
    interrupted = len(sleeps) - full
    parts = {
        "learning": round(1 / (1 + unresolved_hours / max(1, total_surprises) / 4), 3),  # 4 h a surprise halves it
        "rested": round(min(1.0, full / days), 3),
        "interrupted": round(-0.25 * interrupted / days, 3),
        "tired": round(-0.02 * tired_hours / days, 3),
        "cost": round(-0.01 * model.calls / days, 3),
    }
    return {"fitness": round(sum(parts.values()), 3), "parts": parts, "seed": seed, "surprises": total_surprises,
            "lessons": lessons, "full_sleeps": full, "interrupted_sleeps": interrupted, "notes": notes,
            "goals": goals, "model_calls": model.calls, "tired_hours": round(tired_hours, 1),
            "unresolved_hours": round(unresolved_hours, 1),
            "felt": round(valence / world["steps"], 3)}  # its mean mood: reported, never part of the fitness


def score(genome: dict, seeds=(1, 2, 3), model=None, hours: int = 72) -> dict:
    lives = [life(genome, seed, model, hours) for seed in seeds]
    return {"fitness": round(sum(r["fitness"] for r in lives) / len(lives), 3),
            "felt": round(sum(r["felt"] for r in lives) / len(lives), 3), "lives": lives}
