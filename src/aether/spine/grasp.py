"""Her grasp practice (M43, the hands, 12-19): the user's five-finger hand in grasp mode (the four fingers as one,
the thumb on its own) picks things up off the ground on a headless copy of one hand, and the numbers that hold are
kept, thing by thing: the box first, then the ball, the stone, the stick and the cup.

The measure is the task's own: how high the thing came up with the hand, whether it stayed in the hand while held
and shaken a little, and, once held, a little more for holding with less force. Nothing here is a pain or a
penalty ([[body-touch-numbers-only]]). The tries run in Godot on this computer (our own script, numbers in, one
SCORE line out, no network), the same way as the walking practice.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import random
import subprocess
import time

from .walk import GODOT, WORLD

RANGES = {"open": (-1.0, 0.0), "fingers": (0.0, 1.0), "thumb": (0.0, 1.0), "squeeze": (0.1, 1.0),
          "depth": (0.0, 1.0), "offset": (-0.03, 0.03), "close_time": (0.2, 1.0)}
START = {"open": -0.8, "fingers": 0.8, "thumb": 0.8, "squeeze": 0.8, "depth": 0.6, "offset": 0.0, "close_time": 0.5}
THINGS = ("box", "ball", "stone", "stick", "cup")
# each thing a little off the middle four ways, and once shaken while held
TRIALS = [{"at": [0.006, 0.0]}, {"at": [-0.006, 0.0]}, {"at": [0.0, 0.008]}, {"at": [0.0, -0.008]},
          {"at": [0.0, 0.0], "shake": 0.04}]


def godot_try(params: dict, trial: dict, timeout: float = 60.0) -> dict | None:
    """One grasp on a headless hand: how high the thing rose, whether it was held, how far it slipped."""
    try:
        out = subprocess.run([str(GODOT), "--headless", "--path", str(WORLD), "--fixed-fps", "120", "--script",
                              "res://tools/grasp_try.gd", "--", "score", json.dumps({**params, **trial})],
                             capture_output=True, text=True, timeout=timeout,
                             preexec_fn=lambda: os.nice(10)).stdout  # below the daemon itself
    except (OSError, subprocess.SubprocessError):
        return None
    line = next((l for l in out.splitlines() if l.startswith("SCORE")), None)
    if line is None:
        return None
    _, rise, held, slip, _seconds = line.split()
    return {"rise": float(rise), "held": bool(int(held)), "slip": float(slip)}


def measure(params: dict, got: dict | None) -> tuple[float, bool]:
    """(score, held): up to 10 for how far it rose of the 0.3 m lift, 5 for holding it, up to 2 for less force."""
    if got is None:
        return 0.0, False
    score = 10.0 * min(1.0, max(0.0, got["rise"] / 0.3))
    if got["held"]:
        score += 5.0 + 2.0 * (1.0 - float(params.get("squeeze", 1.0)))
    return score, got["held"]


class Practice:
    """The grasp practice's state: the thing being practised, the numbers tried for it, the best score, and the
    numbers that held for each thing mastered (held in every trial)."""

    def __init__(self, state: dict | None = None, run=godot_try, workers: int = 4, rng: random.Random | None = None,
                 clock=time.monotonic):
        state = state or {}
        self.thing = int(state.get("thing", 0))
        self.numbers = dict(state.get("numbers") or START)
        self.best = state.get("best")
        self.sigma = float(state.get("sigma", 0.15))
        self.tries = int(state.get("tries", 0))
        self.mastered = dict(state.get("mastered") or {})
        self.history = list(state.get("history") or [])[-50:]
        self.run, self.workers, self.rng, self.clock = run, workers, rng or random.Random(), clock

    def state(self) -> dict:
        return {"thing": self.thing, "numbers": self.numbers, "best": self.best, "sigma": round(self.sigma, 4),
                "tries": self.tries, "mastered": self.mastered, "history": self.history[-50:]}

    @property
    def done(self) -> bool:
        return self.thing >= len(THINGS)

    def evaluate(self, numbers: dict, pool) -> tuple[float, int]:
        thing = THINGS[self.thing]
        got = list(pool.map(lambda trial: self.run({**numbers, "thing": thing}, trial), TRIALS))
        self.tries += len(TRIALS)
        scored = [measure(numbers, g) for g in got]
        return sum(s for s, _ in scored) / len(TRIALS), sum(1 for _, h in scored if h)

    def _child(self) -> dict:
        kid = {}
        for k, (lo, hi) in RANGES.items():
            v = float(self.numbers.get(k, START[k])) + self.rng.gauss(0, self.sigma) * (hi - lo)
            kid[k] = round(min(hi, max(lo, v)), 3)
        return kid

    def session(self, seconds: float, children: int = 6) -> dict:
        """Practise for about ``seconds``: try changes around the numbers for this thing, keep a better set, and move
        on to the next thing once the numbers hold it in every trial."""
        end = self.clock() + seconds
        began = {"thing": self.thing, "tries": self.tries}
        rounds = kept = 0
        with cf.ThreadPoolExecutor(max_workers=self.workers) as pool:
            if self.best is None and not self.done:
                self.best, held = self.evaluate(self.numbers, pool)
                self._maybe_next(held, pool)
            while self.clock() < end and not self.done:
                rounds += 1
                kids = [self._child() for _ in range(children)]
                results = [self.evaluate(k, pool) for k in kids]
                i = max(range(len(kids)), key=lambda i: results[i][0])
                if results[i][0] > self.best:
                    self.numbers, self.best = kids[i], results[i][0]
                    kept += 1
                    self.sigma = min(0.2, self.sigma * 1.1)
                    self._maybe_next(results[i][1], pool)
                else:
                    self.sigma = max(0.03, self.sigma * 0.85)
        done = {"rounds": rounds, "kept": kept, "tries": self.tries - began["tries"], "from": began["thing"],
                "thing": self.thing, "mastered": sorted(self.mastered)}
        self.history.append({"time": round(time.time()), **done})
        return done

    def _maybe_next(self, held: int, pool) -> None:
        """Held in every trial: these numbers are hers for this thing; the next thing starts from them."""
        while held == len(TRIALS) and not self.done:
            self.mastered[THINGS[self.thing]] = dict(self.numbers)
            self.thing += 1
            self.sigma = 0.15
            if self.done:
                self.best = None
                break
            self.best, held = self.evaluate(self.numbers, pool)
