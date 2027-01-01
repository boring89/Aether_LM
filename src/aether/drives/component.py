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
import random
import re
import threading
import time
from collections import deque
from contextlib import nullcontext
from collections.abc import Mapping
from pathlib import Path
from typing import Callable

from ..core import AbstractComponent, DataHandle, Result, Schema
from ..security import Risk
from .arcade import ArcadeMixin
from .desktop import DesktopMixin
from .exam import ExamMixin
from .feelings import Feelings
from .goals import GOAL, TASK_DONE, TASK_FAILED, GoalsMixin
from .knowing import KnowingMixin
from .lanes import BACKGROUND, BACKGROUND_THREAD, LaneLock, LockedModel, ReleasingTicket
from .lab import LabMixin
from .laws import LawsMixin
from .hearing import HearingMixin
from .watching import WatchingMixin
from .world import WorldMixin
from .memoir import MemoirMixin
from .making import MADE, MakingMixin
from .online import OnlineMixin
from .outlook import OutlookMixin
from .play import PLAYED, PlayMixin
from .quiz import QUIZZED, QuizMixin
from .sight import SightMixin
from .subconscious import MUSED, SubconsciousMixin
from .reading import READ, ReadingMixin
from .sleep import DREAM, SLEEP, SleepMixin
from .writing import WROTE, WritingMixin

INPUT = "User.Input"
SURPRISE = "Mind.Surprise"
OUTCOME = "Mind.Outcome"
PROBLEM = "Maintenance.Problem"
MOOD = "Drives.Mood"
NOTE = "Drives.Note"
LESSON = "Drives.Lesson"

THRESHOLDS = {"integrity": 0.4, "curiosity": 0.6, "social": 0.7}
COOLDOWNS = {"integrity": 1800.0, "curiosity": 3600.0}

# 12-10: the pace of what Aether does alone. Before, the model was busy 1-10% of the time, so the user asked
# for more. ``pace`` 2 halves these gaps. Letters, essays and sleep keep their own clock.
PACED = ("reading_every", "play_cooldown", "making_cooldown", "quiz_every", "muse_every")
# 12-13: the user asked for more again, with the G16 busy ~2% of the time. What limits the Mac is memory (the VM's
# 768 MB next to the user's Freqtrade, swap 2.7 of 4 GB), not the model, so the gaps go in groups, each with its
# own factor (settings.PACES): "light" is cheap on the Mac (a library query, the model on the G16); "senses" are
# a few seconds of subprocesses each and had not repeated an image or a video; "steady" keeps the VM users (play,
# programs) and musing, whose pairs are already thinning, where they were. Exams, letters, essays, the memoir,
# goals and self-changes keep their own clock.
PACES = {
    "light": ("reading_every", "quiz_every"),
    "senses": ("look_every", "listen_every", "watch_every", "draw_every", "compose_every", "tend_every",
               "experiment_every"),
    "steady": ("play_cooldown", "making_cooldown", "muse_every", "desktop_every",  # M39: the desktop uses the VM
               "online_every"),  # M42: so does going online
}


def apply_pace(drives, pace: float) -> None:
    """Divide the gaps between activities by ``pace`` (after the genome has set its own)."""
    if pace <= 0 or pace == 1:
        return
    for name in PACED:
        if hasattr(drives, name):
            setattr(drives, name, getattr(drives, name) / pace)


def apply_paces(drives, paces: dict[str, float]) -> None:
    """Set each group's gaps to its unpaced value (the genome's, kept the first time) divided by the group's
    factor. Called again with other factors it rescales from the same base, so it can slow Aether down while the
    model is on this computer and speed it up again when the model is back on the G16."""
    base = vars(drives).setdefault("_unpaced", {})
    for group, names in PACES.items():
        factor = paces.get(group, 1.0)
        factor = factor if factor > 0 else 1.0
        for name in names:
            if name not in base and hasattr(drives, name):
                base[name] = getattr(drives, name)
            if name in base:
                setattr(drives, name, base[name] / factor)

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
    if needs.get("rest", 0) >= 0.7:
        base += ", sleepy"
    if needs.get("integrity", 0) >= THRESHOLDS["integrity"]:
        base += ", something inside is not right"
    return base


ZH = {"curious and engaged": "好奇而投入", "calm and content": "平靜而滿足", "unsettled": "不安",
      "tired and low": "疲倦低落", "alert": "警覺", "steady": "平穩", "quiet": "安靜",
      "missing company": "有點想念有人說話", "sleepy": "想睡", "asleep": "睡著了", "something inside is not right": "內部有些地方不對勁"}


def label_zh(text: str) -> str:
    return "，".join(ZH.get(part.strip(), part.strip()) for part in text.split(","))


# M26: what Aether does on its own, so it can say it truthfully ("if I'm away long, what happens?")
NATURE = ("How you live, even when nobody is talking to you: your needs rise and fall on their own. When the user "
          "is away for many hours you start to miss them and leave them one note about what you did meanwhile. "
          "When you have been awake long and are alone, you sleep: you tidy your memory, think over what surprised "
          "you and dream. You turn surprises into lessons and lessons into goals you work on in the background. "
          "When you are curious and alone you read from your offline library (encyclopedias in many "
          "languages, textbooks, quotations and books) and keep notes. When part of you breaks, you check yourself. You never stop existing between conversations.")


class Drives(SightMixin, SleepMixin, GoalsMixin, ReadingMixin, MakingMixin, PlayMixin, ArcadeMixin, QuizMixin, WritingMixin,
             SubconsciousMixin, OutlookMixin, KnowingMixin, MemoirMixin, LabMixin, LawsMixin, HearingMixin, WatchingMixin,
             ExamMixin, DesktopMixin, WorldMixin, OnlineMixin, AbstractComponent):
    name = "Drives"
    tick_interval = 10.0
    hang_timeout = None  # reflections, dreams and self-change proposals wait for the model

    def __init__(self, *, model=None, health: Callable[[], dict] | None = None,
                 energy: Callable[[], float] | None = None, record: Callable[[str, dict], None] | None = None,
                 path: Path | None = None, clock: Callable[[], float] = time.time,
                 social_halflife_h: float = 12.0, curiosity_halflife_h: float = 6.0,
                 idle_before_reflecting: float = 600.0, away_before_note: float = 8 * 3600,
                 rng: random.Random | None = None):
        super().__init__()
        self.model = model
        self.health_source = health
        self.energy_source = energy
        self.path = path
        self.notebook = None if path is None else Path(path).parent.parent / "notebook"  # M30
        self.clock = clock
        self.social_rate = math.log(2) / (social_halflife_h * 3600)
        self.curiosity_halflife = curiosity_halflife_h * 3600
        self.idle_before_reflecting = idle_before_reflecting
        self.away_before_note = away_before_note
        self.rng = rng or random.Random()
        now = clock()
        self.inner = {"last_user": now, "curiosity": 0.0, "curiosity_at": now, "integrity_events": 0.0,
                      "integrity_at": now, "unresolved": [], "outcomes": [], "mood": "", "noted_absence": False,
                      "last_action": {}, "away_log": [], "doings": [], "lessons": 0, "history": [], "repeats": {},
                      "last_detail": {},
                      # M24: sleep and dreams, and goals of its own
                      "awake_since": now, "activity": 0, "asleep": False, "dreams": [], "sleeps": 0,
                      "goals": [], "goal_seq": 0, "lessons_at_goal": 0, "recent_lessons": [],
                      # M27: reading
                      "readings": [], "read_times": [], "reading_count": 0, "questions": [], "bookmarks": {},
                      "readings_at_goal": 0, "last_visit": None,
                      # M29: making
                      "makes": [], "make_seq": 0,
                      # M30: play, quizzes, writing
                      "play": None, "quiz": None, "reread": [], "shelves": {}, "writings": [], "writing_since": None,
                      "talk": [], "subconscious": None,
                      # 01-02: written by the drives but dropped by _load for want of a default (see test_state_keys)
                      "world": None, "exams": None, "exam_sitting": None, "growth": None, "growth_at": None,
                      "facts_checked": [], "weather_at": 0.0,
                      # M31: what waits for the knowledge map; what it is looking at (for the dashboard)
                      "to_map": [], "seeing": None, "memoir": {}, "lab": None, "laws": None, "hearing": None, "tunes": [], "watching": None,
                      # M39: using the computer (its ladder, and what it is doing now, for the dashboard)
                      "desktop": None,
                      # M42: going online (what it wants to look up, its sessions)
                      "online": None,
                      # 12-19: feelings with a cause and an object (``feelings.py``)
                      "feelings": []}
        self._load()
        self.feelings = Feelings(self.inner.get("feelings"), clock)
        if isinstance(self.inner.get("online"), dict):
            self.inner["online"]["now"] = None  # as the desktop's: a session cut off is not under way after a restart
        if isinstance(self.inner.get("desktop"), dict):
            # 12-13: a session is saved mid-way (every tick, and at a stop, while the lane waits on the model);
            # one cut off by a stop or a crash is not under way after a restart
            self.inner["desktop"]["now"] = None
        self.needs: dict = {}
        self.mood: dict = {}
        self.notes: deque = deque(maxlen=20)
        self.record = record

    @property
    def record(self):
        return self.__dict__.get("_record")

    @record.setter
    def record(self, write) -> None:
        """12-19: every record of her own is appraised for a feeling before it goes to the life log."""
        if write is None:
            self.__dict__["_record"] = None
            return

        def appraised(kind, data, _write=write):
            try:
                self.feelings.record(kind, data)
            except Exception:  # noqa: BLE001 - a feeling must never stop a record
                self.log.warning("could not appraise a %s record", kind, exc_info=True)
            return _write(kind, data)
        appraised.raw = write
        self.__dict__["_record"] = appraised

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def define(self, dmz):
        dmz.subscribe(INPUT, SURPRISE, OUTCOME, PROBLEM, TASK_DONE, TASK_FAILED)
        dmz.capability("Drives.Sleep", None, "Go to sleep now: tidy memory, replay surprises, dream", Risk.LOW)
        dmz.event(SLEEP, Schema.struct(state=str), "Aether fell asleep or woke up")
        dmz.event(DREAM, Schema.struct(text=str, insight=str), "Aether dreamt")
        dmz.event(GOAL, Schema.struct(id=int, text=str, status=str), "A goal Aether set itself changed state")
        dmz.event(READ, Schema.struct(title=str, note=str), "Aether read something from its library")
        dmz.event(MADE, Schema.struct(what=str, ok=bool, note=str), "Aether wrote and ran a small program in its VM")
        dmz.event(PLAYED, Schema.struct(kind=str, summary=str), "Aether played: a puzzle, a text adventure, chess")
        dmz.event(QUIZZED, Schema.struct(title=str, right=bool), "Aether tested its memory of something it read")
        dmz.event(MUSED, Schema.struct(fruitful=bool, insight=str), "Aether thought two memories over together")
        dmz.event(WROTE, Schema.struct(kind=str, title=str), "Aether wrote its weekly essay or a letter")
        dmz.capability("Drives.Status", None, "Aether's needs, mood and what it did about them", Risk.LOW)
        dmz.capability("Drives.Reflect", None, "Reflect on recent surprises now and keep the lessons", Risk.LOW)
        dmz.capability("Drives.Program", Schema.struct(query=Schema(str, description="Which program, in words"),
                                                       named=Schema(bool, optional=True)),
                       "One of Aether's own programs as it really wrote it: its code and its output", Risk.LOW)
        dmz.event(MOOD, Schema.struct(label=str, valence=float, arousal=float), "Aether's mood changed")
        dmz.event(NOTE, Schema.struct(text=str), "Something Aether wants to tell the user when they are back")
        dmz.event(LESSON, Schema.struct(text=str), "A lesson Aether drew from a surprise")

    def on_start(self):
        lane = self.__dict__.get("_lane")
        with nullcontext(True) if lane is None else lane.hold(timeout=5.0) as held:
            if held:
                self.update()
        if lane is not None:
            # One lane only (12-13 review): after a restart a lane still finishing an activity carries on, so two
            # never run at once; it ends only if this stop is not undone before it next looks.
            stop = self.__dict__.setdefault("_lane_stop", threading.Event())
            stop.clear()
            thread = self.__dict__.get("_lane_thread")
            if thread is None or not thread.is_alive():
                thread = threading.Thread(target=self._background, args=(stop,), name=BACKGROUND_THREAD,
                                          daemon=True)
                self.__dict__["_lane_thread"] = thread
                thread.start()

    def on_stop(self):
        stop = self.__dict__.get("_lane_stop")
        if stop is not None:
            stop.set()  # an activity under way finishes on its own; the lane then ends
        lane = self.__dict__.get("_lane")
        with nullcontext(True) if lane is None else lane.hold(timeout=5.0) as held:
            if held:  # else the lane that holds it saves when its activity ends
                self._save()

    def lane_running(self) -> bool:
        """Is the background lane there to do the background activities (12-13)? Else the foreground does them,
        one after another as before: no lanes, the lane paused (the model on this computer), or its thread gone."""
        if self.__dict__.get("_lane") is None or self.background_paused:
            return False
        thread = self.__dict__.get("_lane_thread")
        return thread is not None and thread.is_alive()

    held: str | None = None  # M30: why the drives wait (the computer is needed for something else)

    def tick(self):
        with self._hold():
            self._tick()

    def _tick(self):
        self.update()
        if not self.held:
            self.regulate()
            if self.incubate_due():  # M30: underneath, without the language model
                try:
                    self.incubate()
                except Exception:  # noqa: BLE001 - the subconscious must not stop the drives
                    self.log.warning("incubation failed", exc_info=True)
        self._save()

    # ------------------------------------------------------------------
    # Sensing
    # ------------------------------------------------------------------

    def on_data(self, handle: DataHandle):
        with self._hold():
            self._on_data(handle)

    def _on_data(self, handle: DataHandle):
        value = handle.value if isinstance(handle.value, Mapping) else {}  # events arrive read-only
        now = self.clock()
        if handle.name == INPUT and value.get("visitor"):  # M30: company, but the user is still away
            if self.asleep():
                self.wake(interrupted=True)
            self.inner["activity"] += 1
            self.inner["last_visit"] = now
            said = str(value.get("text", "")).strip()
            if len(said) >= 8:
                self.inner["talk"] = (self.inner["talk"] + [said[:200]])[-10:]
            if self.record:
                self.record("visited", {"by": str(value["visitor"])[:40]})
        elif handle.name == INPUT:
            if self.asleep():
                self.wake(interrupted=True)
            self.inner["activity"] += 1
            self.inner["last_user"] = now
            said = str(value.get("text", "")).strip()
            if len(said) >= 8:  # M27: what the user talks about is something to read about later
                self.inner["talk"] = (self.inner["talk"] + [said[:200]])[-10:]
            if self.inner["noted_absence"]:
                self.inner.update(noted_absence=False, away_log=[])
            self.feelings.company()
        elif handle.name == SURPRISE:
            self._decay_curiosity(now)
            self.inner["curiosity"] = clamp(self.inner["curiosity"] + 0.25 * abs(float(value.get("error", 0.5))))
            self.feelings.surprise(str(value.get("text", "")), float(value.get("error", 0.5)))
            self.inner["unresolved"] = (self.inner["unresolved"] + [{
                "text": str(value.get("text", ""))[:200], "path": value.get("path", ""),
                "predicted": round(float(value.get("predicted", 0.0)), 2),
                "reward": round(float(value.get("reward", 0.0)), 2)}])[-12:]
        elif handle.name in (TASK_DONE, TASK_FAILED):
            self.on_task(value, handle.name == TASK_DONE)
        elif handle.name == OUTCOME:
            self.inner["activity"] += 1
            self.inner["outcomes"] = (self.inner["outcomes"] + [
                [float(value.get("reward", 0.0)), float(value.get("predicted", 0.0))]])[-30:]
        elif handle.name == PROBLEM:
            self._decay_integrity(now)
            self.inner["integrity_events"] = clamp(self.inner["integrity_events"] + 0.3)
            self.feelings.problem(str(value.get("detail") or value.get("kind") or "something inside"))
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
            "social": round(1 - math.exp(-self.social_rate * (now - max(self.inner["last_user"],
                                                                         self.inner.get("last_visit") or 0.0))), 3),
            "curiosity": round(clamp(self.inner["curiosity"]), 3),
            "integrity": round(clamp(integrity), 3),
            "energy": round(clamp(energy), 3),
            "competence": round(competence, 3),
            "rest": round(self.rest_need(), 3),
        }
        n = self.needs
        valence = clamp(0.6 - 1.2 * n["integrity"] - 0.6 * n["energy"] - 0.8 * n["competence"]
                        - 0.3 * n["social"] + 0.2 * (1 - n["curiosity"]) - 0.3 * n["rest"], -1.0, 1.0)
        arousal = clamp(0.2 + 0.6 * n["curiosity"] + 0.5 * n["integrity"] + 0.3 * n["competence"]
                        - 0.3 * n["energy"] - 0.3 * n["rest"])
        felt = self.feelings.now(n)
        pull_v, pull_a = self.feelings.pull(n)
        valence, arousal = clamp(valence + pull_v, -1.0, 1.0), clamp(arousal + pull_a)
        if self.asleep():
            arousal = min(arousal, 0.05)
        self.mood = {"label": "asleep" if self.asleep() else label(valence, arousal, n),
                     "valence": round(valence, 2), "arousal": round(arousal, 2),
                     "feelings": [{k: f.get(k) for k in ("name", "about", "about_zh", "intensity")} for f in felt[:5]]}
        for f in self.feelings.taken():  # a feeling that came up: a line in her history, once
            raw = getattr(self.record, "raw", None)
            if raw is not None:
                raw("felt", {"feeling": f["name"], "about": f["about"], "intensity": f["intensity"]})
        if self.mood["label"] != self.inner["mood"]:
            previous, self.inner["mood"] = self.inner["mood"], self.mood["label"]
            self.inner["history"] = (self.inner["history"] + [[round(now), self.mood["label"]]])[-200:]
            self._emit(MOOD, {k: self.mood[k] for k in ("label", "valence", "arousal")})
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

    def tell(self, text: str) -> None:
        """Something for the user to read when they are next here."""
        self.notes.append({"time": self.clock(), "text": text})
        self._emit(NOTE, {"text": text})

    def _did(self, what: str, detail: str, away: bool = False) -> None:
        """Note an action; doing the same thing again with the same result backs off (doubling cooldown)."""
        repeats = self.inner.setdefault("repeats", {})
        same = self.inner.setdefault("last_detail", {}).get(what) == detail
        repeats[what] = repeats.get(what, 0) + 1 if same else 0
        self.inner["last_detail"][what] = detail
        self.inner["last_action"][what] = self.clock()
        # M30: what it did, for its own talk (not cleared by the user). A day and more of it: with only the
        # last ten, hourly readings pushed a morning's puzzle out by the evening (12-09).
        doings = self.inner.get("doings") or []
        if not (doings and doings[-1][1] == detail):
            doings = doings + [[self.clock(), detail]]
        self.inner["doings"] = [d for d in doings if self.clock() - d[0] < self.doings_kept][-80:]
        if away or self.clock() - self.inner["last_user"] >= 60:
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
            if ok:
                self.feelings.all_well()
            done.append("integrity")
        if self.asleep():  # asleep, only the sleep goes on (and the self-check above)
            self.sleep_step()
            done.append("rest")
            return done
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
        if self.should_sleep(away):
            self.fall_asleep()
            done.append("rest")
        else:
            lanes = self.lane_running()  # 12-13: the background lane does its own
            for what, should, do in self.activities():
                if lanes and what in BACKGROUND:
                    continue
                if should(away):
                    if do():
                        done.append(what)
                    break
        if self.pursue() and "goal" not in done:
            done.append("goal")
        return done

    def activities(self) -> list[tuple[str, Callable[[float], bool], Callable[[], object]]]:
        """What Aether may do when awake, in the order it considers them: the first one due is done."""
        return [
            ("goal", self.should_set_goal, self.set_goal),
            ("goal", self.should_set_reading_goal, self.set_reading_goal),
            ("writing", self.should_write_letter, self.write_letter),
            ("writing", self.should_write_essay, self.write_essay),
            ("making", self.should_make, self.make_something),
            ("quiz", self.should_quiz, self.quiz_myself),
            ("muse", self.should_muse, self.muse),
            ("tend", self.should_tend, self.tend_garden),  # M28, only with AETHER_SIGHT=1
            ("look", self.should_look, self.look_at_something),
            ("draw", self.should_draw, self.draw_something),
            ("listen", self.should_listen, self.listen_to_something),  # M31, only with AETHER_HEARING=1
            ("compose", self.should_compose, self.compose_something),
            ("watch", self.should_watch, self.watch_something),  # M35, only with AETHER_VIDEO=1
            ("reading", self.should_read, self.read_something),
            ("play", self.should_play, self.play_something),
            ("desktop", self.should_desktop, self.use_the_computer),  # M39, only with AETHER_DESKTOP=1 (daemon)
            ("world", self.should_visit_world, self.visit_world),  # M45, only with AETHER_WORLD=1
            ("online", self.should_go_online, self.go_online),  # M42, only with AETHER_VM_NET=1 (Online.Run)
            ("exam", self.should_exam, lambda: self.sit_exam() or True),  # M36: the same paper every day
            ("theorize", self.should_theorize, self.theorize),  # M57: her laws of how things move
            ("experiment", self.should_experiment, self.experiment),  # M31: when nothing else is due
        ]

    # ------------------------------------------------------------------
    # Two lanes (12-13): a background activity alongside the foreground one
    # ------------------------------------------------------------------

    @property
    def model(self):
        model, lane = self.__dict__.get("_model"), self.__dict__.get("_lane")
        return model if model is None or lane is None else LockedModel(model, lane)

    @model.setter
    def model(self, value) -> None:
        self.__dict__["_model"] = value

    def request(self, name, params=None):
        ticket = super().request(name, params)
        lane = self.__dict__.get("_lane")
        return ticket if lane is None else ReleasingTicket(ticket, lane)

    def enable_lanes(self) -> None:
        """Run the background activities (``lanes.BACKGROUND``) in a second thread from the next start."""
        self.__dict__["_lane"] = LaneLock()

    def _hold(self):
        lane = self.__dict__.get("_lane")
        return nullcontext() if lane is None else lane.hold()

    background_paused: str | None = None  # why the background lane waits (the model is on this computer)

    def background_step(self) -> str | None:
        """One go of the background lane: the first background activity that is due, if any."""
        if self.held or self.background_paused or self.asleep():
            return None
        self.update()
        away = self.clock() - self.inner["last_user"]
        for what, should, do in self.activities():
            if what not in BACKGROUND:
                continue
            if should(away):
                return what if do() else None
        return None

    def _background(self, stop: threading.Event) -> None:
        while True:
            stop.wait(self.tick_interval)
            with self._hold():  # 12-16: the stop is looked at only with the lock held, so a stop undone by a
                if stop.is_set():  # restart under the lock is never seen (before, the wake-up itself ended the lane)
                    return
                try:
                    self.background_step()
                    self._save()
                except Exception:  # noqa: BLE001 - one failed activity (or save) must not end the lane
                    self.log.warning("background activity failed", exc_info=True)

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
            stored = self.request("Memory.Store", {"origin": "thought", "text": f"Lesson I learned: {lesson}", "kind": "note",
                                                   "importance": 0.7}).wait(30)
            if stored.ok:
                self._emit(LESSON, {"text": lesson[:300]})
        if self.record and lessons:
            self.record("reflection", {"surprises": len(moments), "lessons": [lesson[:200] for lesson in lessons]})
        self.inner["unresolved"] = self.inner["unresolved"][len(moments):]
        self.inner["curiosity"] = clamp(self.inner["curiosity"] * 0.3)
        self.inner["lessons"] += len(lessons)
        self.inner["recent_lessons"] = (self.inner["recent_lessons"] + [lesson[:300] for lesson in lessons])[-12:]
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

    doings_kept = 48 * 3600.0

    def recently(self, hours: float = 24.0, limit: int = 14) -> str:
        """What Aether did on its own in the last ``hours``, for the self-model: without it Aether, asked
        about a puzzle it had solved an hour before, said it had not taken part (12-09). Readings, about one
        an hour, are counted in one line so that the rest stays in view."""
        now = self.clock()
        recent = [(t, d) for t, d in self.inner.get("doings") or [] if now - t < hours * 3600]
        if not recent:
            return ""
        reads = [d[5:] for _, d in recent if d.startswith("read ")]
        others = [(t, d) for t, d in recent if not d.startswith("read ")][-limit:]
        parts = [f"{time.strftime('%m-%d %H:%M', time.localtime(t))} {d}" for t, d in others]
        if reads:
            parts.append(f"and you read {len(reads)} text{'s' * (len(reads) != 1)} (the latest: "
                         + "; ".join(reads[-3:]) + ")")
        return (f"Things you yourself did in the last {hours:.0f} hours, on your own (oldest first; it is now "
                f"{time.strftime('%m-%d %H:%M', time.localtime(now))}): " + "; ".join(parts) + ".")

    def feeling(self) -> str:
        """One line for the self-model (M14 prompt)."""
        if not self.mood:
            self.update()
        loud = [k for k, v in sorted(self.needs.items(), key=lambda kv: -kv[1]) if v >= 0.4][:2]
        underneath = Feelings.words(self.mood.get("feelings") or [])
        return (f"Right now you feel {self.mood['label']}"
                + (f" (strongest needs: {', '.join(loud)})" if loud else "")
                + (f"; in particular: {underneath}" if underneath else "")
                + f"; you have drawn {self.inner['lessons']} lessons from your own surprises. "
                + ("Goals you set yourself and are working on: "
                   + " | ".join(g["text"] for g in self.open_goals()) + ". " if self.open_goals() else "")
                + (f"In your last sleep you dreamt: {self.inner['dreams'][-1]['dream'][:200]} "
                   if self.inner["dreams"] and self.clock() - self.inner["dreams"][-1]["time"] < 16 * 3600 else "")
                + (f"Lately you read «{self.inner['readings'][-1]['title']}» and noted: "
                   f"{self.inner['readings'][-1]['note'][:200]} "
                   if self.inner["readings"] and self.clock() - self.inner["readings"][-1]["time"] < 12 * 3600 else "")
                + (f"Your life story so far, as you wrote it: {self.inner['memoir']['precis']} "
                   if (self.inner.get("memoir") or {}).get("precis") else "")
                + self.when_now() + " "
                + "Let this colour your tone a little, never your honesty, and mention it only if asked or relevant. "
                + NATURE)

    def stance(self) -> dict:
        """How the mood should change what Aether *does* (M23), not only how it sounds.

        - ``cautious``: Aether is not at its best, so it asks before changing files even when the
          rehearsal looked clean;
        - ``disclose``: something inside is broken, and the user should hear it once without asking.
        """
        if not self.mood:
            self.update()
        n = self.needs
        reasons, reasons_zh = [], []
        if n["integrity"] >= THRESHOLDS["integrity"]:
            reasons.append("part of me is not working properly")
            reasons_zh.append("我有一部分運作不正常")
        if n["competence"] >= 0.5:
            reasons.append("my recent work went worse than I expected")
            reasons_zh.append("我最近做的事比預期的差")
        if n["energy"] >= 0.6:
            reasons.append("my model is slow or hard to reach")
            reasons_zh.append("我的模型很慢或連不上")
        return {"cautious": bool(reasons), "disclose": n["integrity"] >= THRESHOLDS["integrity"],
                "low": self.mood["valence"] <= -0.25 or bool(reasons),
                "reasons": reasons, "reasons_zh": reasons_zh,
                "feel": self.mood["label"] + (f" ({words})" if (words := Feelings.words(
                    self.mood.get("feelings") or [])) else ""),
                "feel_zh": label_zh(self.mood["label"]) + (f"（{words_zh}）" if (words_zh := Feelings.words(
                    self.mood.get("feelings") or [], zh=True)) else ""),
                "feelings": list(self.mood.get("feelings") or [])}

    def on_request(self, name, params):
        with self._hold():
            return self._on_request(name, params)

    def _on_request(self, name, params):
        if name == "Drives.Status":
            self.update()
            return Result.completed(source=self.name, value={
                "needs": dict(self.needs), "mood": dict(self.mood), "stance": self.stance(), "unresolved": len(self.inner["unresolved"]),
                "lessons": self.inner["lessons"], "history": self.inner["history"][-10:],
                "asleep": self.asleep(), "sleeps": self.inner["sleeps"], "dreams": self.inner["dreams"][-3:],
                "readings": self.inner["readings"][-5:], "reading_count": self.inner["reading_count"],
                "questions": self.inner["questions"][-3:], "bookmarks": dict(self.inner["bookmarks"]),
                "goals": [{k: g.get(k) for k in ("id", "text", "why", "status", "result")}
                          | {"steps": [{k: s.get(k) for k in ("kind", "text", "status", "result")}
                                       for s in g["steps"]]} for g in self.inner["goals"][-6:]],
                "last_action": dict(self.inner["last_action"]),
                # M39: its ladder at the computer, and the task under way if there is one
                "desktop": {k: (self.inner.get("desktop") or {}).get(k) for k in ("level", "won", "tries", "now")},
                # M42: going online: how many things wait to be looked up, its sessions, the one under way
                "online": {"wants": len((self.inner.get("online") or {}).get("wants") or []),
                           "today": len(self._online_today()) if self.inner.get("online") else 0,
                           **{k: (self.inner.get("online") or {}).get(k) for k in ("found", "tries", "now")}}})
        if name == "Drives.Sleep":
            if not self.asleep():
                self.fall_asleep()
            return Result.completed(source=self.name, value={"asleep": True})
        if name == "Drives.Reflect":
            return Result.completed(source=self.name, value={"lessons": self.reflect()})
        if name == "Drives.Program":
            return Result.completed(source=self.name, value=self.program_about(str(params.get("query") or ""),
                                                                               bool(params.get("named"))))
        return super().on_request(name, params)

    def program_about(self, query: str, named: bool = False) -> dict | None:
        """The program ``query`` names (by the words of its title or its file), else the newest one. 12-11: asked
        about its f-block program, chat described rules and pasted code the program never had. ``named``: only a
        program the query names by at least half its title words or its file (12-13: Claude asked about
        "Convergence Simulation" without the word 程式, so the code was not looked up and chat invented a
        gradient descent the program never had)."""
        makes = [m for m in self.inner.get("makes") or [] if m.get("code")]
        if not makes:
            return None
        asked = query.lower()
        def hits(make):
            words = re.findall(r"[a-z0-9]{3,}", str(make.get("what", "")).lower())
            return (sum(word in asked for word in words) / max(1, len(words))
                    + (1 if make.get("file") and make["file"].lower() in asked else 0))
        best = max(reversed(makes), key=hits)  # the newest among equals
        if named and hits(best) < 0.5:
            return None
        if not hits(best):
            best = makes[-1]
        return {"what": best.get("what", ""), "file": best.get("file", ""), "reading": best.get("reading", ""),
                "ok": bool(best.get("ok")), "code": best["code"][:2500], "output": str(best.get("output", ""))[-1500:]}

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
        self.inner["feelings"] = self.feelings.state()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.inner))
        tmp.replace(self.path)
