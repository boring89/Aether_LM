"""Drives (M22): needs that rise and fall, a mood, and behaviour that answers them.

A living thing is not only reactive: it has needs that grow on their own and it
acts to bring them back into range (homeostasis). Aether gets five, each a
*need* from 0 (satisfied) to 1 (urgent):

- **social**: grows while nobody talks to Aether (half way after ~12 h), reset by the user;
- **curiosity**: each surprise (a prediction error of the value model, M13) adds to it, and
  it fades over hours. *Reflecting* on the surprises satisfies it;
- **integrity**: unhealthy or quarantined components, damaged files (M15);
- **energy**: the model is unreachable or requests wait for it (M18), resources run hot;
- **competence**: recent outcomes went worse than Aether expected.

From the needs comes a **mood**: a valence (how well things go) and an arousal
(how much is going on), with a plain-language label. The mood goes into the
self-model (M14), so it colours how Aether speaks, and it is written to the life
log when it changes, so Aether has a history of how it felt.

**Regulation.** A need over its threshold leads to an action, each with a cooldown:

- integrity → ``Maintenance.Check`` (a self-check through the core, as any identity would);
- curiosity, when the user is away → *reflection*: the model is shown what Aether expected
  and what happened, and writes one lesson per surprise into long-term memory;
- social, when the user has been away long → one note for when they come back, telling
  what Aether did meanwhile. Never more than one per absence.

All actions go through the core under the identity ``Drives``, so the policy and the
audit log see them like any other. Drives may not act in the world: no files, no
network, no body.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import deque
from pathlib import Path
from typing import Callable

from ..core import AbstractComponent, DataHandle, Result, Schema
from ..security import Risk

INPUT = "User.Input"
SURPRISE = "Mind.Surprise"
OUTCOME = "Mind.Outcome"
PROBLEM = "Maintenance.Problem"
MOOD = "Drives.Mood"
NOTE = "Drives.Note"
LESSON = "Drives.Lesson"

THRESHOLDS = {"integrity": 0.4, "curiosity": 0.6, "social": 0.7}
COOLDOWNS = {"integrity": 1800.0, "curiosity": 3600.0}

REFLECT_PROMPT = """You are Aether, looking back on moments where things went differently than you expected.
For each moment you see what the request was, how you handled it, how well you expected it to go
(-1 bad .. 1 good) and how it actually went.

Write exactly one line per moment, in the form:
LESSON: <one self-contained sentence about what to do differently or keep doing next time>

Be concrete and honest; no apologies, no preamble."""


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def label(valence: float, arousal: float, needs: dict) -> str:
    """A plain-language name for a point in valence/arousal space, plus the loudest need."""
    if valence >= 0.25:
        base = "curious and engaged" if arousal >= 0.45 else "calm and content"
    elif valence <= -0.25:
        base = "unsettled" if arousal >= 0.45 else "tired and low"
    else:
        base = "alert" if arousal >= 0.45 else "steady"
    if needs.get("social", 0) >= THRESHOLDS["social"]:
        base = ("quiet" if base in ("calm and content", "steady") else base) + ", missing company"
    if needs.get("integrity", 0) >= THRESHOLDS["integrity"]:
        base += ", something inside is not right"
    return base


class Drives(AbstractComponent):
    name = "Drives"
    tick_interval = 10.0
    hang_timeout = 300.0  # a reflection waits for the model

    def __init__(self, *, model=None, health: Callable[[], dict] | None = None,
                 energy: Callable[[], float] | None = None, record: Callable[[str, dict], None] | None = None,
                 path: Path | None = None, clock: Callable[[], float] = time.time,
                 social_halflife_h: float = 12.0, curiosity_halflife_h: float = 6.0,
                 idle_before_reflecting: float = 600.0, away_before_note: float = 8 * 3600):
        super().__init__()
        self.model = model
        self.health_source = health
        self.energy_source = energy
        self.record = record
        self.path = path
        self.clock = clock
        self.social_rate = math.log(2) / (social_halflife_h * 3600)
        self.curiosity_halflife = curiosity_halflife_h * 3600
        self.idle_before_reflecting = idle_before_reflecting
        self.away_before_note = away_before_note
        now = clock()
        self.inner = {"last_user": now, "curiosity": 0.0, "curiosity_at": now, "integrity_events": 0.0,
                      "integrity_at": now, "unresolved": [], "outcomes": [], "mood": "", "noted_absence": False,
                      "last_action": {}, "away_log": [], "lessons": 0, "history": [], "repeats": {},
                      "last_detail": {}}
        self._load()
        self.needs: dict = {}
        self.mood: dict = {}
        self.notes: deque = deque(maxlen=20)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def define(self, dmz):
        dmz.subscribe(INPUT, SURPRISE, OUTCOME, PROBLEM)
        dmz.capability("Drives.Status", None, "Aether's needs, mood and what it did about them", Risk.LOW)
        dmz.capability("Drives.Reflect", None, "Reflect on recent surprises now and keep the lessons", Risk.LOW)
        dmz.event(MOOD, Schema.struct(label=str, valence=float, arousal=float), "Aether's mood changed")
        dmz.event(NOTE, Schema.struct(text=str), "Something Aether wants to tell the user when they are back")
        dmz.event(LESSON, Schema.struct(text=str), "A lesson Aether drew from a surprise")

    def on_start(self):
        self.update()

    def on_stop(self):
        self._save()

    def tick(self):
        self.update()
        self.regulate()
        self._save()

    # ------------------------------------------------------------------
    # Sensing
    # ------------------------------------------------------------------

    def on_data(self, handle: DataHandle):
        value = handle.value if isinstance(handle.value, dict) else {}
        now = self.clock()
        if handle.name == INPUT:
            self.inner["last_user"] = now
            if self.inner["noted_absence"]:
                self.inner.update(noted_absence=False, away_log=[])
        elif handle.name == SURPRISE:
            self._decay_curiosity(now)
            self.inner["curiosity"] = clamp(self.inner["curiosity"] + 0.25 * abs(float(value.get("error", 0.5))))
            self.inner["unresolved"] = (self.inner["unresolved"] + [{
                "text": str(value.get("text", ""))[:200], "path": value.get("path", ""),
                "predicted": round(float(value.get("predicted", 0.0)), 2),
                "reward": round(float(value.get("reward", 0.0)), 2)}])[-12:]
        elif handle.name == OUTCOME:
            self.inner["outcomes"] = (self.inner["outcomes"] + [
                [float(value.get("reward", 0.0)), float(value.get("predicted", 0.0))]])[-30:]
        elif handle.name == PROBLEM:
            self._decay_integrity(now)
            self.inner["integrity_events"] = clamp(self.inner["integrity_events"] + 0.3)
        self.update()

    def _decay_curiosity(self, now: float) -> None:
        elapsed = max(0.0, now - self.inner["curiosity_at"])
        self.inner["curiosity"] *= 0.5 ** (elapsed / self.curiosity_halflife)
        self.inner["curiosity_at"] = now

    def _decay_integrity(self, now: float) -> None:
        elapsed = max(0.0, now - self.inner["integrity_at"])
        self.inner["integrity_events"] *= 0.5 ** (elapsed / 3600)  # a problem an hour ago weighs half
        self.inner["integrity_at"] = now

    def update(self) -> dict:
        now = self.clock()
        self._decay_curiosity(now)
        self._decay_integrity(now)
        away = max(0.0, now - self.inner["last_user"])
        integrity = self.inner["integrity_events"]
        if self.health_source is not None:
            try:
                h = self.health_source()
                total = max(1, int(h.get("total", 1)))
                integrity = max(integrity, h.get("unhealthy", 0) / total * 2 + 0.5 * bool(h.get("quarantined")))
            except Exception:  # noqa: BLE001 - a broken sensor is itself a sign
                integrity = max(integrity, 0.5)
        energy = 0.0
        if self.energy_source is not None:
            try:
                energy = float(self.energy_source())
            except Exception:  # noqa: BLE001
                energy = 0.5
        outcomes = self.inner["outcomes"][-10:]
        disappointment = sum(p - r for r, p in outcomes) / len(outcomes) if outcomes else 0.0
        mean_reward = sum(r for r, _ in outcomes) / len(outcomes) if outcomes else 0.3
        competence = clamp(0.5 * disappointment + 0.5 * (0.3 - mean_reward))
        self.needs = {
            "social": round(1 - math.exp(-self.social_rate * away), 3),
            "curiosity": round(clamp(self.inner["curiosity"]), 3),
            "integrity": round(clamp(integrity), 3),
            "energy": round(clamp(energy), 3),
            "competence": round(competence, 3),
        }
        n = self.needs
        valence = clamp(0.6 - 1.2 * n["integrity"] - 0.6 * n["energy"] - 0.8 * n["competence"]
                        - 0.3 * n["social"] + 0.2 * (1 - n["curiosity"]), -1.0, 1.0)
        arousal = clamp(0.2 + 0.6 * n["curiosity"] + 0.5 * n["integrity"] + 0.3 * n["competence"]
                        - 0.3 * n["energy"])
        self.mood = {"label": label(valence, arousal, n), "valence": round(valence, 2), "arousal": round(arousal, 2)}
        if self.mood["label"] != self.inner["mood"]:
            previous, self.inner["mood"] = self.inner["mood"], self.mood["label"]
            self.inner["history"] = (self.inner["history"] + [[round(now), self.mood["label"]]])[-200:]
            self._emit(MOOD, dict(self.mood))
            if previous and self.record:
                self.record("mood", {"from": previous, "to": self.mood["label"], "needs": dict(n)})
        return self.needs

    # ------------------------------------------------------------------
    # Regulation
    # ------------------------------------------------------------------

    def _due(self, what: str) -> bool:
        last = self.inner["last_action"].get(what, 0.0)
        repeats = self.inner.setdefault("repeats", {}).get(what, 0)
        return self.clock() - last >= COOLDOWNS.get(what, 0.0) * 2 ** min(repeats, 5)

    def _did(self, what: str, detail: str) -> None:
        """Note an action; doing the same thing again with the same result backs off (doubling cooldown)."""
        repeats = self.inner.setdefault("repeats", {})
        same = self.inner.setdefault("last_detail", {}).get(what) == detail
        repeats[what] = repeats.get(what, 0) + 1 if same else 0
        self.inner["last_detail"][what] = detail
        self.inner["last_action"][what] = self.clock()
        if self.clock() - self.inner["last_user"] >= 60:
            log = self.inner["away_log"]
            if log and log[-1][0] == detail:
                log[-1][1] += 1
            else:
                log.append([detail, 1])
            self.inner["away_log"] = log[-10:]

    def regulate(self) -> list[str]:
        done = []
        n, now = self.needs, self.clock()
        away = now - self.inner["last_user"]
        if n.get("integrity", 0) >= THRESHOLDS["integrity"] and self._due("integrity"):
            result = self.request("Maintenance.Check").wait(120)
            ok = result.ok and isinstance(result.value, dict) and result.value.get("ok")
            self._did("integrity", "ran a self-check" + (" (all well)" if ok else " (problems reported)"))
            done.append("integrity")
        if (n.get("curiosity", 0) >= THRESHOLDS["curiosity"] and self.inner["unresolved"]
                and away >= self.idle_before_reflecting and self._due("curiosity")):
            moments = len(self.inner["unresolved"][:8])
            lessons = self.reflect()
            self._did("curiosity", f"thought over {moments} surprise{'s' * (moments != 1)} and kept "
                                   f"{len(lessons)} lesson{'s' * (len(lessons) != 1)}")
            done.append("curiosity")
        if (n.get("social", 0) >= THRESHOLDS["social"] and away >= self.away_before_note
                and not self.inner["noted_absence"]):
            self.note(away)
            done.append("social")
        return done

    def reflect(self) -> list[str]:
        """Turn unresolved surprises into lessons in long-term memory."""
        moments = self.inner["unresolved"][:8]
        if not moments:
            return []
        lessons: list[str] = []
        if self.model is not None:
            listing = "\n".join(f"{i + 1}. request: {m['text']!r}; handled by: {m['path']}; "
                                f"expected: {m['predicted']:+.1f}; actual: {m['reward']:+.1f}"
                                for i, m in enumerate(moments))
            try:
                reply = self.model.chat([{"role": "system", "content": REFLECT_PROMPT},
                                         {"role": "user", "content": listing}])
                text = re.sub(r"<think>.*?</think>", "", reply.content or "", flags=re.S)
                lessons = [m.strip() for m in re.findall(r"LESSON:\s*(.+)", text)][:len(moments)]
            except Exception:  # noqa: BLE001 - no model now: keep the surprises for later
                return []
        for lesson in lessons:
            stored = self.request("Memory.Store", {"text": f"Lesson I learned: {lesson}", "kind": "note",
                                                   "importance": 0.7}).wait(30)
            if stored.ok:
                self._emit(LESSON, {"text": lesson[:300]})
        if self.record and lessons:
            self.record("reflection", {"surprises": len(moments), "lessons": [lesson[:200] for lesson in lessons]})
        self.inner["unresolved"] = self.inner["unresolved"][len(moments):]
        self.inner["curiosity"] = clamp(self.inner["curiosity"] * 0.3)
        self.inner["lessons"] += len(lessons)
        self.update()
        return lessons

    def note(self, away: float) -> str:
        hours = away / 3600
        done = self.inner["away_log"]
        did = [d if n == 1 else f"{d} ({n} times)" for d, n in done]
        text = (f"I missed you: when I wrote this, it had been about {hours:.0f} hours since we last talked. "
                + (f"Meanwhile I {'; '.join(did)}." if did else "It was quiet here.")
                + f" I feel {self.mood.get('label', 'steady')}.")
        self.inner["noted_absence"] = True
        self.notes.append({"time": self.clock(), "text": text})
        self._emit(NOTE, {"text": text})
        if self.record:
            self.record("missed_user", {"hours": round(hours, 1)})
        return text

    # ------------------------------------------------------------------
    # Self-model and requests
    # ------------------------------------------------------------------

    def feeling(self) -> str:
        """One line for the self-model (M14 prompt)."""
        if not self.mood:
            self.update()
        loud = [k for k, v in sorted(self.needs.items(), key=lambda kv: -kv[1]) if v >= 0.4][:2]
        return (f"Right now you feel {self.mood['label']}"
                + (f" (strongest needs: {', '.join(loud)})" if loud else "")
                + f"; you have drawn {self.inner['lessons']} lessons from your own surprises. "
                "Let this colour your tone a little, never your honesty, and mention it only if asked or relevant.")

    def on_request(self, name, params):
        if name == "Drives.Status":
            self.update()
            return Result.completed(source=self.name, value={
                "needs": dict(self.needs), "mood": dict(self.mood), "unresolved": len(self.inner["unresolved"]),
                "lessons": self.inner["lessons"], "history": self.inner["history"][-10:],
                "last_action": dict(self.inner["last_action"])})
        if name == "Drives.Reflect":
            return Result.completed(source=self.name, value={"lessons": self.reflect()})
        return super().on_request(name, params)

    def _emit(self, name: str, value: dict) -> None:
        try:
            self.push(name, value)
        except Exception:  # noqa: BLE001 - not registered (tests) or stopping
            pass

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            saved = json.loads(self.path.read_text())
            self.inner.update({k: v for k, v in saved.items() if k in self.inner})
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.inner))
        tmp.replace(self.path)
