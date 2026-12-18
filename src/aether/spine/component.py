"""The Spine on the bus (M43 S3): Spine.Plan, Spine.Step, Spine.Report. It plans; it requests nothing itself, so
it can never do more than the drives that ask it (docs/m43.md §3). S5: Spine.Learn and Spine.Habit, her body habits
in the world (§5); what a habit does is logged here as the habit's, apart from what she did."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..core.hotswap import HotSwappable
from ..security import Risk
from . import chess, chess_learn, cipher, grasp, walk
from .habits import START, Habits
from .planner import NEEDS, plan

KEEP = 20  # plans kept (the open ones and the last closed)


class SpineComponent(HotSwappable, AbstractComponent):  # M43 S4: its state is on disk
    def __init__(self, folder: Path, clock=time.time):
        super().__init__("Spine")
        self.folder = Path(folder)
        self.clock = clock
        self.lock = threading.Lock()
        self.plans: dict[str, dict] = {}
        self.seq = 0
        self.habits = Habits()
        self.walk_run = walk.godot_try  # M43 S7: one try on a headless copy of her body
        self.grasp_run = grasp.godot_try  # M43 hands (12-19): one grasp on a headless copy of her hand
        self.grasp_share = 1 / 3  # of a practice's time, after walking
        self.chess_thread: threading.Thread | None = None  # 12-19: her chess evaluation, learned from games
        self.chess_last: dict | None = None
        self.chess_workers = 3
        self._chess_eval = (None, None)  # (the file's mtime, the evaluation)
        self.walk_thread: threading.Thread | None = None
        self.walk_last: dict | None = None

    def define(self, dmz):
        dmz.capability("Spine.Plan", Schema.struct(goal=str, kind=Schema(str, optional=True),
                                                   needs=Schema(str, optional=True),
                                                   available=Schema(list, optional=True)),
                       "Lay out the steps towards a goal, each with what must be true after it", Risk.LOW)
        dmz.capability("Spine.Step", Schema.struct(plan_id=str), "The next step of a plan, or DONE or STUCK",
                       Risk.LOW)
        dmz.capability("Spine.Report", Schema.struct(plan_id=str, action=str, ok=bool,
                                                     note=Schema(str, optional=True)),
                       "How a step went; a failed step is tried once more, then the plan is STUCK", Risk.LOW)
        dmz.capability("Spine.Learn", Schema.struct(prev=str, action=str, target=Schema(str, optional=True)),
                       "Count one world action she commanded, after her last one (her habits learn from it)",
                       Risk.LOW)
        dmz.capability("Spine.Look", Schema.struct(
            moves=Schema(list, description="The chess game so far, in UCI from the start"),
            top=Schema(int, minimum=1, maximum=5, optional=True),
            seconds=Schema(float, minimum=0.5, maximum=8.0, optional=True)),
            "M43 S6: her own chess look-ahead: the best few moves, each with its score and expected line",
            Risk.LOW)
        dmz.capability("Spine.Decode", Schema.struct(text=Schema(str, description="A message whose letters were "
                                                                       "all shifted by one secret amount"),
                                                     top=Schema(int, minimum=1, maximum=5, optional=True)),
                       "Her decoding look: the likeliest readings of a shifted message, each with its shift and how "
                       "English it looks", Risk.LOW)
        dmz.capability("Spine.Practise", Schema.struct(
            skill=Schema(str, description="walk (with grasping after it) or chess"),
            op=Schema(str, description="start or status"),
            seconds=Schema(float, minimum=30.0, maximum=3600.0, optional=True)),
            "M43 S7: her walking practice on a headless copy of her body, letting go of the helping hand as she "
            "manages; start runs it in the background, status says how it went", Risk.LOW)
        dmz.capability("Spine.Habit", Schema.struct(prev=str, offered=list),
                       "When she gave no clear command: the body action she most often chose after this one, "
                       "if any; logged as the habit's", Risk.LOW)

    @property
    def path(self) -> Path:
        return self.folder / "plans.json"

    def on_initialize(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            saved = json.loads(self.path.read_text())
            self.plans, self.seq = saved["plans"], int(saved["seq"])
        except (OSError, ValueError, KeyError, TypeError):
            self.plans, self.seq = {}, 0
        try:
            self.habits = Habits(json.loads(self.habits_path.read_text())["counts"])
        except (OSError, ValueError, KeyError, TypeError):
            self.habits = Habits()

    @property
    def habits_path(self) -> Path:
        return self.folder / "habits.json"

    def _save_habits(self) -> None:
        tmp = self.habits_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"counts": self.habits.counts}, ensure_ascii=False))
        tmp.replace(self.habits_path)

    def _save(self) -> None:
        if len(self.plans) > KEEP:
            for old in sorted(self.plans, key=lambda k: self.plans[k]["made"])[:len(self.plans) - KEEP]:
                del self.plans[old]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"plans": self.plans, "seq": self.seq}, ensure_ascii=False))
        tmp.replace(self.path)

    @property
    def walk_path(self) -> Path:
        return self.folder / "walk.json"

    def walk_state(self) -> dict:
        try:
            return json.loads(self.walk_path.read_text())
        except (OSError, ValueError):
            return {}

    @property
    def grasp_path(self) -> Path:
        return self.folder / "grasp.json"

    def grasp_state(self) -> dict:
        try:
            return json.loads(self.grasp_path.read_text())
        except (OSError, ValueError):
            return {}

    def _grasp_practise(self, seconds: float) -> dict:
        """Her hand's practice, after walking: rounds of a few minutes, saved after each."""
        practice = grasp.Practice(self.grasp_state(), run=self.grasp_run)
        end = time.monotonic() + seconds
        total = {"rounds": 0, "kept": 0, "tries": 0, "from": practice.thing}
        while time.monotonic() < end - 5 and not practice.done:
            done = practice.session(min(180.0, end - time.monotonic()))
            for k in ("rounds", "kept", "tries"):
                total[k] += done[k]
            tmp = self.grasp_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(practice.state()))
            tmp.replace(self.grasp_path)
        return {**total, "thing": practice.thing, "mastered": sorted(practice.mastered)}

    def _walk_practise(self, seconds: float) -> None:
        """The practice thread: in rounds of a few minutes, saved after each, so a restart loses little. Walking
        first; the last third of the time (grasp_share) her hand practises grasping."""
        hand = seconds * self.grasp_share if self.grasp_run is not None else 0.0
        seconds -= hand
        state = self.walk_state()
        if not state.get("gait"):
            try:
                state["gait"] = json.loads((walk.WORLD / "gait.json").read_text())
            except (OSError, ValueError):
                state["gait"] = {}
        practice = walk.Practice(state, run=self.walk_run)
        end = time.monotonic() + seconds
        total = {"rounds": 0, "kept": 0, "tries": 0, "help_from": practice.help}
        done = None
        try:
            while time.monotonic() < end - 5:
                done = practice.session(min(180.0, end - time.monotonic()))
                for k in ("rounds", "kept", "tries"):
                    total[k] += done[k]
                tmp = self.walk_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(practice.state()))
                tmp.replace(self.walk_path)
            self.walk_last = {**total, "help": practice.help, "best": round(practice.best, 3) if practice.best is not None else None,
                              "level": practice.level, "ended": self.clock()}
            if hand >= 30:
                self.walk_last["grasp"] = self._grasp_practise(hand)
                self.walk_last["ended"] = self.clock()
        except Exception as exc:  # noqa: BLE001 - reported by status, never raised into the bus
            self.log.warning("walking practice failed: %s", exc)
            self.walk_last = {**total, "error": str(exc)[:200], "ended": self.clock()}

    # ------------------------------------------------------------------ chess: an evaluation learned from games

    @property
    def chess_path(self) -> Path:
        return self.folder / "chess.json"

    def chess_state(self) -> dict:
        try:
            return json.loads(self.chess_path.read_text())
        except (OSError, ValueError):
            return {}

    def chess_evaluation(self):
        """Her learned evaluation if she has kept one (read again when the file changes), else the hand-written."""
        try:
            mtime = self.chess_path.stat().st_mtime
        except OSError:
            return None
        if self._chess_eval[0] != mtime:
            table = self.chess_state().get("table")
            self._chess_eval = (mtime, chess_learn.make_eval(table) if table else None)
        return self._chess_eval[1]

    def _chess_practise(self, seconds: float) -> None:
        practice = chess_learn.Practice(self.chess_state(), workers=self.chess_workers)
        end = time.monotonic() + seconds
        total = {"rounds": 0, "kept": 0, "games": 0, "from": practice.generation}
        try:
            while time.monotonic() < end - 90:  # a round is about a minute and a half
                done = practice.round()
                total["rounds"] += 1
                total["kept"] += done["kept"]
                total["games"] += done["games"]
                total["match"] = done["match"]
                tmp = self.chess_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(practice.state()))
                tmp.replace(self.chess_path)
            self.chess_last = {**total, "generation": practice.generation, "ended": self.clock()}
        except Exception as exc:  # noqa: BLE001 - reported by status, never raised into the bus
            self.log.warning("chess practice failed: %s", exc)
            self.chess_last = {**total, "error": str(exc)[:200], "ended": self.clock()}

    def _chess(self, params) -> Result:
        running = self.chess_thread is not None and self.chess_thread.is_alive()
        if params["op"] == "status":
            state = self.chess_state()
            return Result.completed(source=self.name, value={
                "running": running, "last": self.chess_last, "generation": state.get("generation", 0),
                "games": state.get("games", 0)})
        if params["op"] != "start":
            return self.reject("INVALID_PARAMS", "op is start or status")
        if running:
            return Result.completed(source=self.name, value={"started": False, "running": True})
        self.chess_last = None
        self.chess_thread = threading.Thread(target=self._chess_practise, args=(float(params.get("seconds") or 900),),
                                             name="aether-spine-chess", daemon=True)
        self.chess_thread.start()
        return Result.completed(source=self.name, value={"started": True, "running": True})

    @staticmethod
    def _controller(mastered: dict | None) -> dict | None:
        if not mastered or not mastered.get("gait"):
            return None
        return {**{k.replace("_", "-"): mastered["gait"][k] for k in walk.RANGES if k in mastered["gait"]},
                # her learned feedback: all its weights once any is set, so a weight gone back to zero is sent too
                **({f"w-{i}": w for i, w in enumerate(mastered["policy"])} if any(mastered.get("policy") or []) else {}),
                "help": mastered["help"]}

    def _walk(self, params) -> Result:
        if params["skill"] != "walk":
            return self.reject("INVALID_PARAMS", "walk or chess can be practised here")
        running = self.walk_thread is not None and self.walk_thread.is_alive()
        if params["op"] == "status":
            state = self.walk_state()
            return Result.completed(source=self.name, value={
                "running": running, "last": self.walk_last, "help": walk.LEVELS[min(int(state.get("level", 0)),
                                                                                  len(walk.LEVELS) - 1)],
                "gait": state.get("gait"), "tries": state.get("tries", 0),
                # what her body in the world takes: the gait and help with which every walk arrived (the world's
                # names take hyphens: hip-late, cd-side)
                "controller": self._controller(state.get("mastered")),
                "grasp": sorted((self.grasp_state().get("mastered") or {}))})
        if params["op"] != "start":
            return self.reject("INVALID_PARAMS", "op is start or status")
        if running:
            return Result.completed(source=self.name, value={"started": False, "running": True})
        if self.walk_run is walk.godot_try and not walk.GODOT.exists():
            return self.reject("NOT_AVAILABLE", f"no Godot at {walk.GODOT}")
        self.walk_last = None
        self.walk_thread = threading.Thread(target=self._walk_practise, args=(float(params.get("seconds") or 1200),),
                                            name="aether-spine-walk", daemon=True)
        self.walk_thread.start()
        return Result.completed(source=self.name, value={"started": True, "running": True})

    def on_request(self, name, params):
        if name == "Spine.Decode":  # no lock: it holds no state
            if len(params["text"]) > 2000:
                return self.reject("INVALID_PARAMS", "at most 2000 characters")
            return Result.completed(source=self.name, value=cipher.look(params["text"], int(params.get("top") or 3)))
        if name == "Spine.Practise":  # no lock: it starts a thread or reads a file
            return self._chess(params) if params["skill"] == "chess" else self._walk(params)
        if name == "Spine.Look":  # no lock: it holds no state, and a search must not block plans
            pos = chess.Position.from_fen()
            for text in params["moves"]:
                move = pos.parse(str(text))
                if move is None:
                    return self.reject("INVALID_PARAMS", f"{text!r} is not a legal move here")
                pos = pos.play(move)
            seen = chess.Search(seconds=float(params.get("seconds") or 4.0),
                                evaluate=self.chess_evaluation()).look(pos, int(params.get("top") or 3))
            for m in seen["moves"]:
                m["says"] = chess.describe(m["score"])
            return Result.completed(source=self.name, value=seen)
        with self.lock:
            if name == "Spine.Plan":
                needs = params.get("needs") or "knowledge"
                available = set(params["available"]) if params.get("available") is not None else None
                laid = plan(needs, available=available, kind=params.get("kind") or "goal")
                self.seq += 1
                plan_id = f"p{self.seq}"
                self.plans[plan_id] = {"goal": str(params["goal"])[:300], "kind": params.get("kind") or "goal",
                                       "needs": needs, "planner": "goal-astar", "steps": laid["steps"], "at": 0,
                                       "tries": 0, "state": "stuck" if laid["stuck"] else "open",
                                       "why": laid["stuck"], "made": self.clock()}
                self._save()
                return Result.completed(source=self.name, value=dict(self.plans[plan_id], plan_id=plan_id))
            if name == "Spine.Learn":
                self.habits.learn(str(params["prev"]) or START, str(params["action"]), params.get("target"))
                self._save_habits()
                return Result.completed(source=self.name, value={"learned": True})
            if name == "Spine.Habit":
                offered = [a for a in params["offered"] if isinstance(a, dict)]
                picked = self.habits.suggest(str(params["prev"]) or START, offered)
                if picked:
                    with (self.folder / "habit_log.jsonl").open("a") as f:
                        f.write(json.dumps({"time": self.clock(), "by": "habit", "after": params["prev"],
                                            **picked}, ensure_ascii=False) + "\n")
                return Result.completed(source=self.name, value=picked or {})
            if name in ("Spine.Step", "Spine.Report"):
                entry = self.plans.get(str(params["plan_id"]))
                if entry is None:
                    return self.reject("NO_PLAN", f"there is no plan {params['plan_id']}")
                if name == "Spine.Report":
                    self._report(entry, str(params["action"]), bool(params["ok"]), str(params.get("note") or ""))
                    self._save()
                return Result.completed(source=self.name, value=self._next(entry))
        return super().on_request(name, params)

    @staticmethod
    def _next(entry: dict) -> dict:
        if entry["state"] != "open":
            return {"state": entry["state"].upper(), "why": entry.get("why")}
        if entry["at"] >= len(entry["steps"]):
            return {"state": "DONE"}
        return {"state": "STEP", **entry["steps"][entry["at"]]}

    def _report(self, entry: dict, action: str, ok: bool, note: str) -> None:
        if entry["state"] != "open":
            return
        names = [s["action"] for s in entry["steps"]]
        if action not in names[entry["at"]:]:
            return
        index = names.index(action, entry["at"])
        if index != entry["at"]:  # a report on a later step means the ones before it were done (she may skip)
            entry["at"], entry["tries"] = index, 0
        if ok:
            entry["at"], entry["tries"] = index + 1, 0
            if entry["at"] >= len(names):
                entry["state"] = "done"
        else:
            entry["tries"] += 1
            if entry["tries"] >= 2:
                entry.update(state="stuck", why=f"{action} failed twice: {note}"[:300])
