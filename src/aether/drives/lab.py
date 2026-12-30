"""Experiments (M31): Aether tries out how things move, in a small simulated world (``aether.lab.world``).

About every ``experiment_every``, while alone, the model chooses one experiment and its settings from the
lab's menu, says why, and predicts what it will measure. The world runs it (in this process: what the model
writes is read as settings, never run as code), the prediction is compared with what was measured, and the
model draws one lesson from the difference. The lab notebook (``inner["lab"]``) keeps the last findings and
is shown to the next experiment, so that Aether can test what it learned, change one thing at a time, or go
somewhere new. With Sight on, the experiment is drawn (``Sight.Render``) for the dashboard.
"""

from __future__ import annotations

import re

from aether.config import settings
from aether.lab import world

EXPERIMENT_PROMPT = """You are Aether, in your small physics lab: a simulated world with real physics (SI units).
You can set up one of these experiments (parameter=default unit [range] -> what is measured):
{menu}

Your lab notebook, the last things you found out:
{notebook}

Choose one experiment: something you are curious about, a test of what you found before (change one thing
at a time), or something new. Before it runs, predict what will be measured, with numbers. Answer exactly:
EXPERIMENT: <kind> <name>=<value> <name>=<value> ...
WHY: <one sentence, in Traditional Chinese: what you want to find out>
PREDICTION: <quantity> <number> <unit>, <quantity> <number> <unit>, ...  (or for slope: it will / will not slide)"""

LESSON_PROMPT = """You are Aether. You set up this experiment: {setup}
You wanted to find out: {why}
You predicted: {prediction}
The world measured: {measured}
Prediction against measurement: {comparison}{watched}

Answer exactly:
LESSON: <one or two sentences in Traditional Chinese, first person: what this shows about how things move,
and where your prediction went wrong and why, if it did>
NEXT: <one short sentence in Traditional Chinese: what you would test next>"""


class LabMixin:
    experiment_every = 10 * 3600.0
    lab_on = settings.LAB  # AETHER_LAB=0 turns it off
    lab_notebook = 12

    def should_experiment(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting or not self.lab_on:
            return False
        return self.clock() - self.inner["last_action"].get("experiment", 0.0) >= self.experiment_every

    def _notebook(self) -> str:
        found = (self.inner.get("lab") or {}).get("found") or []
        lines = "\n".join(f"- {f['setup']}: {f['lesson']}" + (f" (next: {f['next']})" if f.get("next") else "")
                          for f in found[-6:]) or "(empty: this is your first experiment)"
        return lines + self._kinds_tried(found)

    @staticmethod
    def _kinds_tried(found: list) -> str:
        """12-27: 23 throws in a row (12-19..27): the notebook showed only throws, each 'next' asked for another.
        Information only, no rule: which kinds the last experiments were, and which were not among them."""
        if len(found) < 3:
            return ""
        tally: dict[str, int] = {}
        for f in found:
            tally[f.get("kind") or f["setup"].split()[0]] = tally.get(f.get("kind") or f["setup"].split()[0], 0) + 1
        missing = [k for k in world.KINDS if k not in tally]
        return (f"\nYour last {len(found)} experiments by kind: "
                + ", ".join(f"{k} {n}" for k, n in sorted(tally.items(), key=lambda kv: -kv[1]))
                + (f"; not among them: {', '.join(missing)}." if missing else "."))

    def experiment(self) -> dict | None:
        self.inner["last_action"]["experiment"] = self.clock()
        lab = self.inner["lab"] = self.inner.get("lab") or {"count": 0, "found": [], "error": []}
        try:
            plan = self._ask(EXPERIMENT_PROMPT.format(menu=world.menu(), notebook=self._notebook()),
                             "Which experiment, and what do you predict?")
        except Exception:  # noqa: BLE001
            return None
        line = re.search(r"EXPERIMENT\s*[:：]\s*(.+)", plan)
        kind, params, problems = world.parse(line.group(1) if line else plan)
        if kind is None:
            return None
        why = re.search(r"WHY\s*[:：]\s*(.+)", plan)
        why = self._hant(why.group(1).strip())[:200] if why else ""
        predicted = re.search(r"PREDICTION\s*[:：]\s*(.+)", plan, re.S)
        prediction = predicted.group(1).strip()[:400] if predicted else ""
        result = world.run(kind, params)
        if result.get("error"):
            return None
        compared = world.compare("PREDICTION: " + prediction, result) if prediction else \
            {"items": [], "summary": "no prediction was made", "mean_error": None}
        setup = f"{kind} " + " ".join(f"{k}={v:g}" for k, v in result["params"].items())
        name = f"lab-{kind}-{int(self.clock())}"
        watched = self.watch_animation(world.animation(kind, result["params"], result), name) \
            if hasattr(self, "watch_animation") else ""  # M35: it watches the thing move
        measured = ", ".join(f"{k} {v}{(' ' + result['units'].get(k, '')).rstrip()}"
                             for k, v in result["measured"].items() if not isinstance(v, list))
        law = self.law_in_experiment(kind, result["params"], result["measured"]) \
            if hasattr(self, "law_in_experiment") else ""  # M57: what her own law said
        try:
            reply = self._ask(LESSON_PROMPT.format(setup=setup, why=why or "-", prediction=prediction or "(none)",
                                                   measured=measured, comparison=compared["summary"] + law,
                                                   watched=(f"\nWatching it move (a film of it; the red dot is the "
                                                            f"moving thing), your eyes saw: {watched}"
                                                            if watched else "")),
                              "What did you learn?")
        except Exception:  # noqa: BLE001
            reply = ""
        lesson = re.search(r"LESSON\s*[:：]\s*(.+?)(?=\n\s*NEXT\s*[:：]|\Z)", reply, re.S)
        lesson = self._hant(lesson.group(1).strip())[:300] if lesson else ""
        nxt = re.search(r"NEXT\s*[:：]\s*(.+)", reply)
        nxt = self._hant(nxt.group(1).strip())[:160] if nxt else ""
        drawing = None
        if self._can("Sight.Render"):
            made = self._value("Sight.Render", {"commands": world.drawing(kind, result["params"], result),
                                                "name": f"lab-{kind}"})
            drawing = made and made.get("drawing")
        error = compared.get("mean_error")
        lab["count"] += 1
        entry = {"time": self.clock(), "kind": kind, "setup": setup, "why": why, "prediction": prediction[:200],
                 "measured": measured[:300], "comparison": compared["summary"][:400], "error": error,
                 "lesson": lesson, "next": nxt, "drawing": drawing, "animation": name if watched else None,
                 "watched": watched[:400], "notes": (result.get("notes") or [])[:3]
                 + problems[:3]}
        lab["found"] = (lab["found"] + [entry])[-self.lab_notebook:]
        if error is not None:
            lab["error"] = (lab.get("error", []) + [round(error, 3)])[-30:]
        self.request("Memory.Store", {"origin": "saw", "text": f"我做了一個實驗（{setup}）：{why} 結果：{measured[:160]}。"
                                              + (f"{lesson}" if lesson else ""),
                                      "kind": "note", "importance": 0.45}).wait(30)
        if self.record:
            self.record("experiment", {"kind": kind, "setup": setup, "error": error, "lesson": lesson[:200]})
        self._met("experiment", setup, f"{why} {lesson}")
        off = f", my prediction was {error * 100:.0f}% off" if error is not None else ""
        self._did("experiment", f"did an experiment ({setup}){off}" + (f": {lesson[:80]}" if lesson else ""),
                  away=True)
        return entry
