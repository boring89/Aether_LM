"""Reflex games (M43, the middle layer): small real-time games played by a controller she writes, ``act(state)``,
called every tick with no model in the loop. This file is self-contained (standard library only): its text is put
in front of her controller and run in her VM, so her code never runs on the host.

Two games, both original:
- catch: a basket at the bottom of a field catches fruit falling from the top;
- lander: a small craft lands on a pad under gravity, with wind at the higher levels.

Each game is deterministic for a seed and a level. ``score`` is 0..100: the task's own measure.
"""

import math
import random

TICKS = {"catch": 300, "lander": 600}


class Catch:
    """A field 20 wide and 15 high. The basket sits at the bottom (y 0), ``width`` wide, centred on ``x``, and moves
    by at most 1 a tick. Fruit appears at the top and falls; from level 3 it drifts sideways, from level 5 the
    drift changes with gusts. A fruit is caught when it reaches y 0 within the basket's width."""

    W, H = 20.0, 15.0
    RULES = (
        "catch: a field 20 wide (x 0..20) and 15 high (y 0..15). Your basket is at the bottom, centred at x, "
        "`width` wide, and moves at most 1 a tick. Fruit falls from the top; at level 3 and up it drifts sideways "
        "(vx), at level 5 the drift changes in gusts. A fruit is caught when it reaches y 0 within half the "
        "basket's width of x. state = {'x', 'width', 'fruits': [{'x','y','vx','vy'}] (vy is negative: falling), "
        "'tick', 'ticks_left', 'level'}. act(state) returns 'left', 'right' or 'stay' (or -1, 1, 0). "
        "Score: the share of fruit caught, 0..100.")

    def __init__(self, seed, level):
        self.rng = random.Random(seed * 7919 + level)
        self.level = level
        self.width = 4.0 if level <= 1 else 3.0 if level <= 3 else 2.4
        self.x = self.W / 2
        self.fruits = []
        self.tick = 0
        self.spawned = self.caught = 0
        self.every = max(6, 14 - 2 * level)
        self.done = False

    def state(self):
        return {"x": round(self.x, 3), "width": self.width, "tick": self.tick, "level": self.level,
                "ticks_left": TICKS["catch"] - self.tick,
                "fruits": [{k: round(v, 3) for k, v in f.items()} for f in self.fruits]}

    def step(self, action):
        move = {"left": -1, "right": 1, "stay": 0}.get(action, action) if isinstance(action, str) else action
        try:
            move = max(-1.0, min(1.0, float(move)))
        except (TypeError, ValueError):
            move = 0.0
        self.x = max(0.0, min(self.W, self.x + move))
        if self.tick % self.every == 0:
            vx = 0.0 if self.level < 3 else self.rng.uniform(-0.25, 0.25) * (self.level - 2) / 2
            self.fruits.append({"x": self.rng.uniform(1, self.W - 1), "y": self.H, "vx": vx,
                                "vy": -self.rng.uniform(0.35, 0.5 + 0.08 * self.level)})
            self.spawned += 1
        gust = self.rng.uniform(-0.15, 0.15) if self.level >= 5 and self.tick % 25 == 0 else 0.0
        kept = []
        for f in self.fruits:
            f["vx"] += gust
            f["x"] = max(0.0, min(self.W, f["x"] + f["vx"]))
            f["y"] += f["vy"]
            if f["y"] <= 0:
                self.caught += abs(f["x"] - self.x) <= self.width / 2
            else:
                kept.append(f)
        self.fruits = kept
        self.tick += 1
        self.done = self.tick >= TICKS["catch"]

    @property
    def score(self):
        landed = self.spawned - len(self.fruits)
        return round(100.0 * self.caught / landed, 1) if landed else 0.0


class Lander:
    """A craft starts high above the ground, away from the pad, drifting. Gravity pulls it down at 1.6 a second
    squared; the main engine pushes up at 4, the side jets sideways at 1; each costs fuel. Wind from level 3, gusts
    at level 5. It lands when it reaches the ground: softly (falling slower than 2, sideways slower than 1) on the
    pad is a full score."""

    DT = 0.1
    RULES = (
        "lander: your craft starts high up and away from the pad. Each tick is 0.1 s. Gravity pulls down at 1.6; "
        "the main engine pushes up at 4 and the side jets push sideways at 1, both while fuel lasts. From level 3 "
        "there is wind, at level 5 in gusts. state = {'x', 'y' (height above the ground), 'vx', 'vy' (negative: "
        "falling), 'fuel', 'pad' (the x of the pad's middle), 'pad_half' (half its width), 'wind' (what you "
        "can feel of it now), 'tick', 'ticks_left', 'level'}. act(state) returns {'main': 0 or 1, 'side': -1, 0 "
        "or 1}. Score: 100 for a soft landing on the pad (falling slower than 2 and sideways slower than 1 when "
        "you touch the ground); less the harder or farther you land; a little more for fuel left.")

    def __init__(self, seed, level):
        rng = random.Random(seed * 104729 + level)
        self.rng, self.level = rng, level
        self.pad = rng.uniform(-20, 20)
        self.pad_half = 4.0 if level <= 2 else 3.0
        self.x = self.pad + rng.choice((-1, 1)) * rng.uniform(5, 10 + 3 * level)
        self.y = rng.uniform(40, 60)
        self.vx = rng.uniform(-1.5, 1.5)
        self.vy = rng.uniform(-2.0, 0.0)
        self.fuel = 100.0 - 5 * level
        self.wind = 0.0 if level < 3 else rng.uniform(-0.4, 0.4) * (level - 2) / 2
        self.tick = 0
        self.done = False
        self.touch = None

    def state(self):
        return {"x": round(self.x, 3), "y": round(self.y, 3), "vx": round(self.vx, 3), "vy": round(self.vy, 3),
                "fuel": round(self.fuel, 2), "pad": round(self.pad, 3), "pad_half": self.pad_half,
                "wind": round(self.wind, 3), "tick": self.tick, "ticks_left": TICKS["lander"] - self.tick,
                "level": self.level}

    def step(self, action):
        main = side = 0
        if isinstance(action, dict):
            try:
                main = 1 if float(action.get("main", 0)) > 0 else 0
                side = max(-1, min(1, int(round(float(action.get("side", 0))))))
            except (TypeError, ValueError):
                main = side = 0
        if self.fuel <= 0:
            main = side = 0
        self.fuel = max(0.0, self.fuel - (main * 1.0 + abs(side) * 0.3) * self.DT * 10)
        if self.level >= 5 and self.tick % 20 == 0:
            self.wind = max(-0.8, min(0.8, self.wind + self.rng.uniform(-0.3, 0.3)))
        ax = side * 1.0 + self.wind
        ay = -1.6 + main * 4.0
        self.vx += ax * self.DT
        self.vy += ay * self.DT
        self.x += self.vx * self.DT
        self.y += self.vy * self.DT
        self.tick += 1
        if self.y <= 0:
            self.y = 0.0
            self.touch = {"vx": self.vx, "vy": self.vy, "off": abs(self.x - self.pad)}
            self.done = True
        elif self.tick >= TICKS["lander"]:
            self.done = True

    @property
    def score(self):
        if self.touch is None:
            return 0.0
        t = self.touch
        on_pad = t["off"] <= self.pad_half
        soft = t["vy"] > -2.0 and abs(t["vx"]) < 1.0
        if on_pad and soft:
            return round(min(100.0, 90.0 + self.fuel / 10.0), 1)
        hard = max(0.0, -t["vy"] - 2.0) + max(0.0, abs(t["vx"]) - 1.0)
        far = max(0.0, t["off"] - self.pad_half)
        return round(max(0.0, 70.0 - 12.0 * hard - 3.0 * far), 1)


GAMES = {"catch": Catch, "lander": Lander}


def play(game, level, seeds, act, keep_frames=3):
    """Run ``act`` on each seed; per seed the score, why it stopped, and a few frames from the end."""
    out = []
    for seed in seeds:
        g = GAMES[game](seed, level)
        frames, err = [], None
        while not g.done:
            s = g.state()
            try:
                a = act(s)
            except Exception as exc:  # her controller's own error: the game stops there
                err = (type(exc).__name__ + ": " + str(exc))[:200]
                break
            frames.append({"state": s, "action": a if isinstance(a, (str, int, float, dict)) else repr(a)[:40]})
            frames = frames[-keep_frames:]
            g.step(a)
        out.append({"seed": seed, "score": g.score if err is None else 0.0, "error": err,
                    "end": frames[-keep_frames:], **({"touch": {k: round(v, 2) for k, v in g.touch.items()}}
                                                      if getattr(g, "touch", None) else {})})
    return out
