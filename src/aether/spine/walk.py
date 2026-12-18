"""Her walking practice (M43 S7, planner 3's first step, docs/m43.md §3-4): the cerebellum part. Her body's gait
numbers are tuned by trying them on a copy of her body, headless and faster than real time, and the hand that
holds her up while she walks is let go of step by step as she manages without it.

The measure is the task's own: how far towards the goal she got, whether she arrived standing, how soon. A fall
only ends the try; nothing here is a pain or a penalty ([[body-touch-numbers-only]]). Plain Python; the tries run
in Godot on this computer (our own script, numbers in, one SCORE line out, no network).
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import math
import os
import random
import subprocess
import time
from pathlib import Path

GODOT = Path(os.environ.get("AETHER_GODOT", str(Path.home() / "aether-world-godot/Godot.app/Contents/MacOS/Godot")))
WORLD = Path(__file__).resolve().parents[3] / "godot" / "world"

RANGES = {
    "step": (0.22, 0.45), "early": (0.3, 0.8), "hip": (0.1, 0.8), "hip_late": (-0.2, 0.5), "knee": (-1.6, -0.3),
    "ankle": (-0.3, 0.6), "cd": (0.0, 1.2), "cv": (0.0, 0.8), "cd_side": (0.0, 1.2), "cv_side": (0.0, 0.8),
    "width": (-0.05, 0.15), "lean": (-0.1, 0.25), "stance_knee": (-0.3, 0.0), "stance_ankle": (-0.3, 0.3),
    "turn": (0.3, 2.0), "slow": (0.0, 1.0), "stop_cd": (0.0, 1.5), "stop_cv": (0.0, 1.5), "k_pace": (0.0, 0.5),
    "torso_kp": (300.0, 1500.0), "torso_kd": (20.0, 150.0),
}
# The helping hand while walking, as a share of what M51 gives (400 N·m upright, 400 N lift, 600 N lead). Each
# level is let go of once the gait arrives standing in every trial with it; 0 is walking on her own.
LEVELS = (1.0, 0.5, 0.25, 0.15, 0.1, 0.05, 0.0)
FULL = {"walk_limit": 400.0, "lift_limit": 400.0, "lead_limit": 600.0}

# the walks tried: eight directions, a shove each way, two behind her, on to a second goal, and after getting up;
# every other one on a ground of triangles like the world's land
TRIALS = [{"goal": [round(10 * math.sin(a * math.pi / 4), 2), round(-10 * math.cos(a * math.pi / 4), 2)]}
          for a in range(8)] + [{"goal": [0, -10], "push": 50}, {"goal": [0, -10], "push": -50},
                                {"goal": [3, 10]}, {"goal": [-4, 9]},
                                {"goal": [0, -6], "then": [5, -3]}, {"goal": [-4, -8], "lie": True}]
for _i, _trial in enumerate(TRIALS):
    if _i % 2 == 0:
        _trial["ground"] = "mesh"


# M43 (12-19): her learned feedback (ragdoll.gd's policy): 10 numbers in, 7 corrections out, starting at zero
POLICY_SIZE = 70
POLICY_STEP = 0.05  # the spread of a change to one weight


def help_numbers(level: float) -> dict:
    return {k: round(v * level, 1) for k, v in FULL.items()}


def godot_try(params: dict, trial: dict, timeout: float = 90.0) -> dict | None:
    """One walk on a headless copy of her body: where she ended, whether she fell, the seconds, the help used."""
    arg = json.dumps({**params, **trial})
    try:
        out = subprocess.run([str(GODOT), "--headless", "--path", str(WORLD), "--fixed-fps", "120", "--script",
                              "res://tools/ragdoll_try.gd", "--", "score", arg], capture_output=True, text=True,
                             timeout=timeout, preexec_fn=lambda: os.nice(10)).stdout  # below the daemon itself
    except (OSError, subprocess.SubprocessError):
        return None
    line = next((l for l in out.splitlines() if l.startswith("SCORE")), None)
    if line is None:
        return None
    _, x, z, fell, t, used = line.split()
    return {"at": [float(x), float(z)], "fell": bool(int(fell)), "seconds": float(t), "help": float(used)}


def measure(trial: dict, got: dict | None) -> tuple[float, bool]:
    """The task's own measure of one walk: metres gained towards the goal, plus arriving standing and soon.
    Returns (score, arrived)."""
    if got is None:
        return 0.0, False
    gx, gz = trial.get("then", trial["goal"])
    start = math.hypot(*trial["goal"]) + math.hypot(gx - trial["goal"][0], gz - trial["goal"][1])
    left = math.hypot(got["at"][0] - gx, got["at"][1] - gz)
    arrived = not got["fell"] and left < 1.0
    score = start - left
    if arrived:
        score += 5.0 + max(0.0, 16.0 - got["seconds"]) * 0.3
    return score, arrived


class Practice:
    """The state of her walking practice: the gait she walks with, the help level she manages, her best score
    there, and a step size. ``run`` is one try; ``workers`` how many tries at once."""

    def __init__(self, state: dict | None = None, run=godot_try, workers: int = 4, rng: random.Random | None = None,
                 clock=time.monotonic):
        state = state or {}
        self.gait = dict(state.get("gait") or {})
        self.level = int(state.get("level", 0))
        self.best = state.get("best")
        self.sigma = float(state.get("sigma", 0.12))
        self.tries = int(state.get("tries", 0))
        self.history = list(state.get("history") or [])[-50:]
        # the gait and help with which every walk arrived: what her body in the world gets, never the level
        # still being practised
        self.mastered = state.get("mastered")
        self.policy = list(state.get("policy") or [0.0] * POLICY_SIZE)
        self.learn_policy = True
        self.run, self.workers, self.rng, self.clock = run, workers, rng or random.Random(), clock

    def state(self) -> dict:
        return {"gait": self.gait, "policy": self.policy, "level": self.level, "best": self.best, "sigma": round(self.sigma, 4),
                "mastered": self.mastered,
                "tries": self.tries, "history": self.history[-50:]}

    @property
    def help(self) -> float:
        return LEVELS[min(self.level, len(LEVELS) - 1)]

    def evaluate(self, gait: dict, level: float, pool, policy: list | None = None) -> tuple[float, int]:
        params = {**gait, **help_numbers(level)}
        policy = self.policy if policy is None else policy
        if any(policy):
            params["policy"] = policy
        got = list(pool.map(lambda trial: self.run(params, trial), TRIALS))
        self.tries += len(TRIALS)
        scored = [measure(trial, g) for trial, g in zip(TRIALS, got)]
        return sum(s for s, _ in scored) / len(TRIALS), sum(1 for _, a in scored if a)

    def _child(self) -> dict:
        kid = {}
        for k, (lo, hi) in RANGES.items():
            v = float(self.gait.get(k, (lo + hi) / 2)) + self.rng.gauss(0, self.sigma) * (hi - lo)
            kid[k] = round(min(hi, max(lo, v)), 3)
        for k, v in self.gait.items():  # numbers not tuned here (pace) stay as they are
            kid.setdefault(k, v)
        return kid

    def session(self, seconds: float, children: int = 6) -> dict:
        """Practise for about ``seconds``: try changes around the gait at this help level, keep a better one, and
        let go of the help a step when the gait arrives in every walk. Returns what happened, in numbers."""
        end = self.clock() + seconds
        began = {"level": self.help, "best": self.best, "tries": self.tries}
        rounds = kept = 0
        with cf.ThreadPoolExecutor(max_workers=self.workers) as pool:
            if self.best is None:
                self.best, arrived = self.evaluate(self.gait, self.help, pool)
                self._maybe_let_go(arrived, pool)
            while self.clock() < end:
                rounds += 1
                # half the children change the gait, half her learned feedback (when it is being learned)
                kids = [(self._child(), self.policy) if c % 2 == 0 or not self.learn_policy
                        else (self.gait, self._policy_child()) for c in range(children)]
                results = [self.evaluate(g, self.help, pool, p) for g, p in kids]
                i = max(range(len(kids)), key=lambda i: results[i][0])
                if results[i][0] > self.best:
                    (self.gait, self.policy), self.best = kids[i], results[i][0]
                    kept += 1
                    self.sigma = min(0.15, self.sigma * 1.1)
                    self._maybe_let_go(results[i][1], pool)
                else:
                    self.sigma = max(0.02, self.sigma * 0.85)
        done = {"rounds": rounds, "kept": kept, "tries": self.tries - began["tries"], "help_from": began["level"],
                "help": self.help, "best": round(self.best, 3) if self.best is not None else None}
        self.history.append({"time": round(time.time()), **done})
        return done

    def _policy_child(self) -> list:
        """A change to a few of her feedback weights (a sparse step: most stay as they are)."""
        kid = list(self.policy)
        for i in self.rng.sample(range(POLICY_SIZE), 8):
            kid[i] = round(max(-2.0, min(2.0, kid[i] + self.rng.gauss(0, POLICY_STEP) * (1 + 4 * self.sigma))), 4)
        return kid

    def _maybe_let_go(self, arrived: int, pool) -> None:
        """Every walk arrived: try the next level of help with the same gait; its score is the new best there."""
        while arrived == len(TRIALS):
            self.mastered = {"gait": dict(self.gait), "help": self.help, "policy": list(self.policy)}
            if self.level >= len(LEVELS) - 1:
                break
            self.level += 1
            self.best, arrived = self.evaluate(self.gait, self.help, pool)
            self.sigma = 0.12
