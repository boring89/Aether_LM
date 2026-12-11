"""A small physics lab (M31): a deterministic 2D world in SI units where Aether runs experiments.

Aether never writes code here. It picks one of a handful of experiment kinds and fills in named
parameters in plain text (``EXPERIMENT: bounce height=2 e=0.7``), says what it expects to happen, the
world runs, and the numbers come back to compare with what it said.

The kinds:

* ``throw``    a ball thrown from a height with a speed and an angle, optional air drag, any gravity;
* ``bounce``   a ball dropped onto the floor, losing energy at each bounce (restitution ``e``);
* ``pendulum`` a pendulum of any start angle (no small-angle shortcut), optionally damped;
* ``slope``    a block let go on an incline with static and kinetic friction;
* ``collide``  two balls meeting on a line;
* ``spring``   a mass on a spring, optionally damped.

Motion is integrated with a fixed step (``DT`` = 1 ms, fourth-order Runge-Kutta where the force depends
on the state; constant forces are integrated exactly). The step grows only when a run would otherwise
need more than ``MAX_STEPS`` steps, and no run goes past ``MAX_TIME`` simulated seconds. Bounces and
collisions are events: the motion between them is exact. Everything is pure stdlib and deterministic:
the same parameters always give the same numbers.

Every kind has a spec (``KINDS``): its parameters with units, defaults and allowed ranges (values outside
are clamped, and the clamping is reported in ``notes``), and the quantities it measures. ``menu()`` lists
them for a prompt; ``parse`` reads what the model wrote; ``run`` runs it; ``compare`` lines up a
prediction with the measurements; ``drawing`` makes a 600×400 picture for ``Sight.Render``.
Nothing here calls a model.
"""

from __future__ import annotations

import bisect
import math
import re
from typing import NamedTuple

DT = 0.001          # s, the base time step
MAX_TIME = 60.0     # s, no run simulates longer than this
MAX_STEPS = 40_000  # no run takes more steps than this (the step grows instead)
TRACE_POINTS = 40


class Param(NamedTuple):
    unit: str
    default: float
    low: float
    high: float
    about: str
    aliases: tuple = ()


class Measure(NamedTuple):
    unit: str
    about: str
    aliases: tuple = ()


_G = Param("m/s²", 9.81, 0.1, 50.0, "gravity (9.81 on Earth, 1.62 Moon, 3.71 Mars)",
           ("g", "grav", "gravity_acceleration", "重力"))

KINDS: dict[str, dict] = {
    "throw": {
        "about": "a ball thrown from a height; lands on the floor",
        "words": ("throw", "projectile", "launch", "toss", "cannon", "拋", "投擲", "丟"),
        "params": {
            "height": Param("m", 0.0, 0.0, 100.0, "launch height above the floor", ("h", "start_height", "高度")),
            "speed": Param("m/s", 10.0, 0.0, 100.0, "launch speed", ("v", "v0", "velocity", "launch_speed",
                                                                     "initial_speed", "速度")),
            "angle": Param("°", 45.0, -89.0, 89.0, "launch angle above horizontal",
                           ("theta", "θ", "launch_angle", "elevation", "角度")),
            "drag": Param("1/m", 0.0, 0.0, 1.0, "air drag k, deceleration k·v² (0 = vacuum, ~0.01 a ball in air)",
                          ("air", "air_drag", "drag_coefficient", "k", "cd", "阻力")),
            "gravity": _G,
        },
        "measures": {
            "range": Measure("m", "horizontal distance to landing", ("range", "distance", "lands at", "射程",
                                                                     "距離")),
            "flight_time": Measure("s", "time in the air", ("flight time", "time of flight", "time in the air",
                                                            "air time", "airtime", "hang time", "飛行時間", "滯空")),
            "max_height": Measure("m", "highest point above the floor", ("max height", "maximum height",
                                                                         "peak height", "highest point", "apex",
                                                                         "最高")),
            "landing_speed": Measure("m/s", "speed on landing", ("landing speed", "impact speed",
                                                                 "speed at landing", "final speed", "落地速度")),
        },
    },
    "bounce": {
        "about": "a ball dropped onto the floor, bouncing",
        "words": ("bounce", "bouncing", "drop", "彈跳", "反彈"),
        "params": {
            "height": Param("m", 1.0, 0.01, 100.0, "drop height", ("h", "drop_height", "start_height", "高度")),
            "e": Param("", 0.7, 0.0, 1.0, "restitution: rebound speed / impact speed",
                       ("restitution", "cor", "coefficient_of_restitution", "bounciness", "恢復係數")),
            "gravity": _G,
        },
        "measures": {
            "first_bounce": Measure("m", "height of the first bounce", ("first bounce", "1st bounce",
                                                                        "first rebound", "第一次")),
            "second_bounce": Measure("m", "height of the second bounce", ("second bounce", "2nd bounce",
                                                                          "second rebound", "第二次")),
            "bounces": Measure("", "bounces higher than 1 cm", ("number of bounces", "bounces", "彈跳次數")),
            "rest_time": Measure("s", "time until it rests", ("rest time", "time to rest", "comes to rest",
                                                              "at rest", "rests after", "stops after",
                                                              "total time", "靜止")),
        },
    },
    "pendulum": {
        "about": "a pendulum let go from an angle (any angle, no small-angle shortcut)",
        "words": ("pendulum", "swing", "單擺", "擺"),
        "params": {
            "length": Param("m", 1.0, 0.05, 100.0, "string length", ("l", "len", "string", "長度", "擺長")),
            "angle": Param("°", 10.0, 0.0, 179.0, "start angle from straight down",
                           ("theta", "θ", "start_angle", "amplitude", "角度")),
            "damping": Param("1/s", 0.0, 0.0, 5.0, "damping b in θ'' = -(g/L)·sinθ - b·θ'",
                             ("b", "damp", "friction", "阻尼")),
            "gravity": _G,
        },
        "measures": {
            "period": Measure("s", "time of one full swing (from zero crossings)", ("period", "週期", "周期")),
            "decay": Measure("", "amplitude ratio per period (1 = no loss)", ("decay", "amplitude ratio", "衰減")),
            "amplitude_after_5": Measure("°", "amplitude after 5 periods", ("amplitude after 5",
                                                                           "after 5 periods", "after 5 swings")),
        },
    },
    "slope": {
        "about": "a block let go at rest at the top of an incline",
        "words": ("slope", "incline", "ramp", "inclined", "斜面", "斜坡"),
        "params": {
            "angle": Param("°", 30.0, 0.0, 89.0, "incline angle", ("theta", "θ", "incline", "slope_angle", "角度")),
            "mu_s": Param("", 0.5, 0.0, 2.0, "static friction coefficient",
                          ("μs", "μ_s", "mus", "static", "static_friction", "mu_static", "靜摩擦")),
            "mu_k": Param("", 0.4, 0.0, 2.0, "kinetic friction coefficient (at most mu_s)",
                          ("μk", "μ_k", "muk", "kinetic", "kinetic_friction", "mu_kinetic", "sliding_friction",
                           "動摩擦")),
            "length": Param("m", 2.0, 0.1, 100.0, "length of the incline", ("l", "distance", "len", "長度")),
            "gravity": _G,
        },
        "measures": {
            "slides": Measure("yes/no", "whether the block starts to slide", ()),
            "acceleration": Measure("m/s²", "acceleration along the incline", ("acceleration", "accelerates",
                                                                               "加速度")),
            "time": Measure("s", "time to reach the bottom", ("time to the bottom", "time to reach the bottom",
                                                              "reaches the bottom in", "time", "takes", "時間")),
            "speed": Measure("m/s", "speed at the bottom", ("speed at the bottom", "final speed", "speed",
                                                            "速度")),
        },
    },
    "collide": {
        "about": "two balls on a line, ball 1 on the left, ball 2 on the right, 1 m apart",
        "words": ("collide", "collision", "crash", "impact", "碰撞"),
        "params": {
            "m1": Param("kg", 1.0, 0.01, 1000.0, "mass of ball 1", ("mass1", "mass_1", "m_1", "ma")),
            "m2": Param("kg", 1.0, 0.01, 1000.0, "mass of ball 2", ("mass2", "mass_2", "m_2", "mb")),
            "v1": Param("m/s", 2.0, -100.0, 100.0, "velocity of ball 1 (+ = to the right)",
                        ("u1", "v_1", "speed1", "velocity1", "va")),
            "v2": Param("m/s", 0.0, -100.0, 100.0, "velocity of ball 2 (+ = to the right)",
                        ("u2", "v_2", "speed2", "velocity2", "vb")),
            "e": Param("", 1.0, 0.0, 1.0, "restitution: 1 elastic, 0 they stick",
                       ("restitution", "cor", "coefficient_of_restitution", "恢復係數")),
        },
        "measures": {
            "v1_after": Measure("m/s", "velocity of ball 1 after", ("v1 after", "v1'", "ball 1 after",
                                                                    "first ball after", "final v1")),
            "v2_after": Measure("m/s", "velocity of ball 2 after", ("v2 after", "v2'", "ball 2 after",
                                                                    "second ball after", "final v2")),
            "momentum_before": Measure("kg·m/s", "total momentum before", ("momentum before", "initial momentum")),
            "momentum_after": Measure("kg·m/s", "total momentum after", ("momentum after", "final momentum",
                                                                         "total momentum")),
            "energy_before": Measure("J", "kinetic energy before", ("kinetic energy before", "energy before",
                                                                    "ke before", "initial energy")),
            "energy_after": Measure("J", "kinetic energy after", ("kinetic energy after", "energy after",
                                                                  "ke after", "final energy")),
            "energy_lost": Measure("J", "kinetic energy lost", ("energy lost", "energy loss", "lost")),
        },
    },
    "spring": {
        "about": "a mass on a horizontal spring, pulled out and let go",
        "words": ("spring", "oscillator", "彈簧"),
        "params": {
            "k": Param("N/m", 10.0, 0.1, 10000.0, "spring constant", ("stiffness", "spring_constant", "constant",
                                                                     "勁度")),
            "mass": Param("kg", 1.0, 0.01, 100.0, "mass", ("weight", "質量")),
            "damping": Param("kg/s", 0.0, 0.0, 100.0, "damping c, force -c·v", ("c", "b", "damp", "friction",
                                                                              "阻尼")),
            "stretch": Param("m", 0.1, -2.0, 2.0, "start stretch from rest length",
                             ("x0", "x", "displacement", "amplitude", "extension", "pull", "伸長")),
        },
        "measures": {
            "period": Measure("s", "time of one full oscillation (from zero crossings)", ("period", "週期",
                                                                                          "周期")),
            "decay": Measure("", "amplitude ratio per period (1 = no loss)", ("decay", "amplitude ratio", "衰減")),
            "amplitude_after_5": Measure("m", "amplitude after 5 periods", ("amplitude after 5",
                                                                           "after 5 periods", "after 5 cycles")),
        },
    },
}

# ---------------------------------------------------------------------------- the menu


def _num(x: float) -> str:
    return f"{x:g}"


def menu() -> str:
    """A compact listing of the kinds, their parameters and what each measures, for a prompt."""
    lines = []
    for kind, spec in KINDS.items():
        params = ", ".join(f"{name}={_num(p.default)}{(' ' + p.unit) if p.unit else ''} "
                           f"[{_num(p.low)}..{_num(p.high)}]" for name, p in spec["params"].items())
        measures = ", ".join(f"{name}{(' ' + m.unit) if m.unit else ''}" for name, m in spec["measures"].items())
        lines.append(f"{kind}: {spec['about']}. {params} -> {measures}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------- parsing what the model wrote

_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_WORD = r"[^\W\d][\w'′]*"
_ASSIGN = re.compile(rf"((?:{_WORD}[ \t_-]+){{0,2}}{_WORD})[ \t]*(=|:|：)?[ \t]*({_NUMBER})")
_UNITS = {"m", "s", "kg", "deg", "degs", "degree", "degrees", "rad", "n", "j", "ms", "cm", "meter", "meters",
          "metre", "metres", "second", "seconds", "sec", "secs", "per", "mps", "m/s", "n/m", "kg/s", "1/s", "1/m"}
_STOP = {"is", "of", "at", "to", "the", "a", "an", "and", "with", "about", "approx", "approximately", "set",
         "be", "equals", "equal", "around", "from", "by", "use", "using", "on", "in", "for", "then"}
_LABEL = re.compile(r"(?:experiment|kind|type)\s*[:=：]?\s*([^\W\d]+)", re.IGNORECASE)
_CUT = re.compile(r"predict|預測|i expect|expectation|guess", re.IGNORECASE)


def _kind_of(word: str) -> str | None:
    word = word.lower()
    for kind, spec in KINDS.items():
        if word == kind or word in spec["words"] or word.rstrip("s") in spec["words"]:
            return kind
    return None


def _find_kind(text: str) -> str | None:
    label = _LABEL.search(text)
    if label and _kind_of(label.group(1)):
        return _kind_of(label.group(1))
    best, where = None, len(text) + 1
    low = text.lower()
    for kind, spec in KINDS.items():
        for word in (kind,) + spec["words"]:
            pattern = re.escape(word) if not word.isascii() else rf"\b{re.escape(word)}"
            hit = re.search(pattern, low)
            if hit and hit.start() < where:
                best, where = kind, hit.start()
    return best


def _lookup(kind: str) -> dict[str, str]:
    table = {}
    for name, p in KINDS[kind]["params"].items():
        table[name.lower()] = name
        for alias in p.aliases:
            table[alias.lower()] = name
    return table


def parse(text: str) -> tuple[str | None, dict[str, float], list[str]]:
    """Read an experiment from what the model wrote: ``(kind, params, problems)``.

    Forgiving: ``EXPERIMENT: bounce height=2 e=0.7``, ``kind: throw; speed 10 m/s; angle 45°`` or one
    parameter per line all work. Units are ignored; anything after a prediction is not read. Unknown
    parameters are reported in ``problems`` and left out. Values are not clamped here (``run`` does it).
    """
    problems: list[str] = []
    text = text or ""
    cut = _CUT.search(text)
    head = text[:cut.start()] if cut and cut.start() > 0 else text
    kind = _find_kind(head) or _find_kind(text)
    if kind is None:
        return None, {}, [f"no experiment kind found; choose one of: {', '.join(KINDS)}"]
    table = _lookup(kind)
    params: dict[str, float] = {}
    for match in _ASSIGN.finditer(head.replace("°", " ")):
        phrase, sep, number = match.group(1).lower(), match.group(2), match.group(3)
        words = [w for w in re.split(r"[ \t_-]+", phrase) if w]
        if phrase in table:
            name = table[phrase]
        elif (words[-1] == "m" and sep and "mass" in KINDS[kind]["params"]
              and all(w in _UNITS or w in _STOP for w in words)):
            name = "mass"
        else:
            words = [w for w in words if w not in _STOP and w not in _UNITS]
            if not words or _kind_of(words[-1]) == kind and len(words) == 1:
                continue
            name = (table.get("_".join(words[-2:])) or table.get("".join(words[-2:])) or table.get(words[-1]))
            if name is None and words[-1] in ("mu", "μ", "friction") and kind == "slope":
                for both in ("mu_s", "mu_k"):
                    params[both] = float(number)
                continue
            if name is None:
                if _kind_of(words[-1]) is None and words[-1] not in ("experiment", "kind", "type"):
                    problems.append(f"unknown parameter '{' '.join(words)}' for {kind} (ignored)")
                continue
        try:
            value = float(number)
        except ValueError:
            problems.append(f"could not read the number for {name}")
            continue
        if name in params and params[name] != value:
            problems.append(f"{name} given twice; using {_num(value)}")
        params[name] = value
    return kind, params, problems


# ---------------------------------------------------------------------------- running it


def _sig(x, digits: int = 4):
    if x is None or isinstance(x, (bool, str)):
        return x
    if isinstance(x, int):
        return x
    if not math.isfinite(x):
        return None
    return float(f"{x:.{digits}g}") + 0.0


def _settle(kind: str, params: dict | None) -> tuple[dict[str, float], list[str]]:
    spec, notes, values = KINDS[kind]["params"], [], {}
    table = _lookup(kind)
    given = {}
    for key, value in (params or {}).items():
        name = table.get(str(key).lower())
        if name is None:
            notes.append(f"unknown parameter '{key}' ignored")
        else:
            given[name] = value
    for name, p in spec.items():
        value = given.get(name, p.default)
        try:
            value = float(value)
        except (TypeError, ValueError):
            notes.append(f"{name} '{value}' is not a number; using {_num(p.default)}")
            value = p.default
        if not math.isfinite(value):
            notes.append(f"{name} is not finite; using {_num(p.default)}")
            value = p.default
        if value < p.low or value > p.high:
            clamped = min(p.high, max(p.low, value))
            notes.append(f"clamped {name} {_num(value)} to {_num(clamped)}{(' ' + p.unit) if p.unit else ''}")
            value = clamped
        values[name] = value
    if kind == "slope" and values["mu_k"] > values["mu_s"]:
        notes.append(f"clamped mu_k {_num(values['mu_k'])} to mu_s {_num(values['mu_s'])}")
        values["mu_k"] = values["mu_s"]
    return values, notes


def _thin(rows: list, n: int = TRACE_POINTS) -> list:
    if len(rows) <= n:
        return rows
    step = (len(rows) - 1) / (n - 1)
    return [rows[round(i * step)] for i in range(n)]


def _step_size(horizon: float, finest: float = DT) -> float:
    return max(finest, horizon / MAX_STEPS)


def _throw(p: dict) -> dict:
    g, k = p["gravity"], p["drag"]
    a = math.radians(p["angle"])
    x, y, vx, vy = 0.0, p["height"], p["speed"] * math.cos(a), p["speed"] * math.sin(a)
    notes = []
    if y <= 0.0 and vy <= 0.0:
        return {"measured": {"range": 0.0, "flight_time": 0.0, "max_height": 0.0,
                             "landing_speed": _sig(p["speed"])},
                "trace": [[0.0, 0.0]], "trace_axes": ["x m", "y m"], "steps": 0, "sim_time": 0.0,
                "notes": ["the ball starts on the floor heading down: it lands at once"]}
    free = (vy + math.sqrt(vy * vy + 2 * g * y)) / g
    horizon = MAX_TIME if k > 0 else min(MAX_TIME, 3 * free + 1.0)
    dt = _step_size(horizon)

    def acc(vx, vy):
        if k == 0.0:
            return 0.0, -g
        s = math.hypot(vx, vy)
        return -k * s * vx, -g - k * s * vy

    t, top, rows, steps, landed = 0.0, y, [[0.0, y]], 0, None
    stride = max(1, int(free / dt / 200))
    while t < horizon:
        ax1, ay1 = acc(vx, vy)
        ax2, ay2 = acc(vx + ax1 * dt / 2, vy + ay1 * dt / 2)
        ax3, ay3 = acc(vx + ax2 * dt / 2, vy + ay2 * dt / 2)
        ax4, ay4 = acc(vx + ax3 * dt, vy + ay3 * dt)
        nx = x + dt * (vx + dt / 6 * (ax1 + ax2 + ax3))
        ny = y + dt * (vy + dt / 6 * (ay1 + ay2 + ay3))
        nvx = vx + dt / 6 * (ax1 + 2 * ax2 + 2 * ax3 + ax4)
        nvy = vy + dt / 6 * (ay1 + 2 * ay2 + 2 * ay3 + ay4)
        steps += 1
        if ny < 0.0:
            f = y / (y - ny)
            landed = (t + f * dt, x + f * (nx - x), vx + f * (nvx - vx), vy + f * (nvy - vy))
            break
        x, y, vx, vy, t = nx, ny, nvx, nvy, t + dt
        top = max(top, y)
        if steps % stride == 0:
            rows.append([x, y])
    if landed is None:
        notes.append(f"still in the air after {_num(round(t, 2))} s; stopped")
        measured = {"range": None, "flight_time": None, "max_height": _sig(top), "landing_speed": None}
        end_t = t
    else:
        lt, lx, lvx, lvy = landed
        rows.append([lx, 0.0])
        measured = {"range": _sig(lx), "flight_time": _sig(lt), "max_height": _sig(top),
                    "landing_speed": _sig(math.hypot(lvx, lvy))}
        end_t = lt
    trace = [[_sig(a, 4), _sig(b, 4)] for a, b in _thin(rows)]
    return {"measured": measured, "trace": trace, "trace_axes": ["x m", "y m"], "steps": steps,
            "sim_time": _sig(end_t), "notes": notes}


def _bounce_segments(h: float, e: float, g: float) -> tuple[list, list, float | None]:
    """Flights as (start time, upward speed, start height); bounce heights; the time it comes to rest."""
    t0 = math.sqrt(2 * h / g)
    segments, heights = [(0.0, 0.0, h)], []
    t, v = t0, g * t0
    while True:
        v *= e
        rise = v * v / (2 * g)
        if rise < 1e-6:
            return segments, heights, t
        if t > MAX_TIME:
            return segments, heights, None
        segments.append((t, v, 0.0))
        heights.append(rise)
        t += 2 * v / g


def _bounce_height_at(segments: list, starts: list, g: float, t: float) -> float:
    i = max(0, bisect.bisect_right(starts, t) - 1)
    s, v, y0 = segments[i]
    return max(0.0, y0 + v * (t - s) - g / 2 * (t - s) ** 2)


def _bounce(p: dict) -> dict:
    h, e, g = p["height"], p["e"], p["gravity"]
    segments, heights, rest = _bounce_segments(h, e, g)
    notes = []
    if rest is None:
        notes.append(f"still bouncing after {_num(MAX_TIME)} s; stopped")
    end = rest if rest is not None else MAX_TIME
    starts = [s[0] for s in segments]
    trace = [[_sig(end * i / TRACE_POINTS), _sig(_bounce_height_at(segments, starts, g, end * i / TRACE_POINTS))]
             for i in range(TRACE_POINTS + 1)]
    measured = {"first_bounce": _sig(heights[0] if heights else 0.0),
                "second_bounce": _sig(heights[1] if len(heights) > 1 else 0.0),
                "bounces": sum(1 for x in heights if x > 0.01), "rest_time": _sig(rest),
                "bounce_heights": [_sig(x) for x in heights[:10]]}
    return {"measured": measured, "trace": trace, "trace_axes": ["t s", "y m"], "steps": len(segments),
            "sim_time": _sig(end), "notes": notes}


def _oscillate(acc, x0: float, period_guess: float) -> dict:
    """Run x'' = acc(x, v) from rest at x0 with RK4: zero crossings, peaks and samples."""
    horizon = min(MAX_TIME, 10 * period_guess)
    dt = _step_size(horizon, min(DT, period_guess / 500))
    total = int(horizon / dt)
    stride = max(1, total // TRACE_POINTS)
    x, v, t = x0, 0.0, 0.0
    crossings, peaks, samples = [], [abs(x0)], [(0.0, x0)]
    h2, h6 = dt / 2, dt / 6
    for i in range(1, total + 1):
        a1 = acc(x, v)
        v2 = v + a1 * h2
        a2 = acc(x + v * h2, v2)
        v3 = v + a2 * h2
        a3 = acc(x + v2 * h2, v3)
        v4 = v + a3 * dt
        a4 = acc(x + v3 * dt, v4)
        nx = x + h6 * (v + 2 * v2 + 2 * v3 + v4)
        nv = v + h6 * (a1 + 2 * a2 + 2 * a3 + a4)
        if (x > 0.0) != (nx > 0.0) and x != nx:
            crossings.append(t + dt * x / (x - nx))
        if v * nv < 0.0:
            peaks.append(max(abs(x), abs(nx)))
        x, v, t = nx, nv, t + dt
        if i % stride == 0:
            samples.append((t, x))
    period = None
    if len(crossings) >= 2:
        period = 2 * (crossings[-1] - crossings[0]) / (len(crossings) - 1)
    decay = None
    if len(peaks) >= 3 and peaks[0] > 0:
        n = (len(peaks) - 1) // 2
        decay = (peaks[2 * n] / peaks[0]) ** (1 / n)
    after5 = peaks[10] if len(peaks) > 10 else None
    return {"period": period, "decay": decay, "after5": after5, "peaks": peaks, "samples": samples,
            "steps": total, "time": t}


def _large_angle_factor(angle_deg: float) -> float:
    k = math.sin(math.radians(angle_deg) / 2)
    a, b = 1.0, math.sqrt(max(1e-12, 1 - k * k))
    for _ in range(30):
        a, b = (a + b) / 2, math.sqrt(a * b)
    return 1 / a  # = 2K(k)/π


def _pendulum(p: dict) -> dict:
    length, g, b = p["length"], p["gravity"], p["damping"]
    th0 = math.radians(p["angle"])
    notes = []
    if th0 == 0.0:
        notes.append("started hanging straight down: nothing moves")
    w2 = g / length
    guess = 2 * math.pi * math.sqrt(length / g) * _large_angle_factor(p["angle"])
    out = _oscillate(lambda th, w: -w2 * math.sin(th) - b * w, th0, guess)
    if out["period"] is None and th0 != 0.0:
        notes.append("it never swung through the bottom (too much damping or too short a run)")
    trace = [[_sig(t), _sig(length * math.sin(th)), _sig(-length * math.cos(th))] for t, th in out["samples"]]
    measured = {"period": _sig(out["period"]), "decay": _sig(out["decay"]),
                "amplitude_after_5": _sig(math.degrees(out["after5"])) if out["after5"] is not None else None,
                "amplitudes": [_sig(math.degrees(a)) for a in out["peaks"][:12]]}
    return {"measured": measured, "trace": _thin(trace, TRACE_POINTS + 1), "trace_axes": ["t s", "x m", "y m"],
            "steps": out["steps"], "sim_time": _sig(out["time"]), "notes": notes}


def _spring(p: dict) -> dict:
    k, m, c, x0 = p["k"], p["mass"], p["damping"], p["stretch"]
    notes = []
    if x0 == 0.0:
        notes.append("started at its rest length: nothing moves")
    guess = 2 * math.pi * math.sqrt(m / k)
    out = _oscillate(lambda x, v: -(k / m) * x - (c / m) * v, x0, guess)
    if out["period"] is None and x0 != 0.0:
        notes.append("it never passed through the rest length (too much damping)")
    trace = [[_sig(t), _sig(x)] for t, x in out["samples"]]
    measured = {"period": _sig(out["period"]), "decay": _sig(out["decay"]),
                "amplitude_after_5": _sig(out["after5"]), "amplitudes": [_sig(a) for a in out["peaks"][:12]]}
    return {"measured": measured, "trace": _thin(trace, TRACE_POINTS + 1), "trace_axes": ["t s", "x m"],
            "steps": out["steps"], "sim_time": _sig(out["time"]), "notes": notes}


def _slope(p: dict) -> dict:
    th, g, length = math.radians(p["angle"]), p["gravity"], p["length"]
    slides = math.tan(th) > p["mu_s"]
    if not slides:
        return {"measured": {"slides": False, "acceleration": 0.0, "time": None, "speed": 0.0},
                "trace": [[0.0, 0.0]], "trace_axes": ["t s", "s m"], "steps": 0, "sim_time": 0.0,
                "notes": ["static friction holds it: it stays where it is"]}
    a = g * (math.sin(th) - p["mu_k"] * math.cos(th))
    notes = []
    guess = math.sqrt(2 * length / a) if a > 0 else MAX_TIME
    horizon = min(MAX_TIME, 1.05 * guess + DT)
    dt = _step_size(horizon)
    s, v, t, steps, rows, done = 0.0, 0.0, 0.0, 0, [[0.0, 0.0]], None
    stride = max(1, int(horizon / dt / 200))
    while t < horizon:
        ns, nv = s + v * dt + a * dt * dt / 2, v + a * dt  # constant force: exact
        steps += 1
        if ns >= length:
            f = (length - s) / (ns - s)
            done = (t + f * dt, v + f * (nv - v))
            break
        s, v, t = ns, nv, t + dt
        if steps % stride == 0:
            rows.append([t, s])
    if done is None:
        notes.append(f"it slid {_num(round(s, 3))} m but did not reach the bottom in {_num(round(t, 2))} s")
        measured = {"slides": True, "acceleration": _sig(a), "time": None, "speed": None}
        end = t
    else:
        rows.append([done[0], length])
        measured = {"slides": True, "acceleration": _sig(a), "time": _sig(done[0]), "speed": _sig(done[1])}
        end = done[0]
    return {"measured": measured, "trace": [[_sig(a_), _sig(b_)] for a_, b_ in _thin(rows)],
            "trace_axes": ["t s", "s m"], "steps": steps, "sim_time": _sig(end), "notes": notes}


def _collide(p: dict) -> dict:
    m1, m2, v1, v2, e = p["m1"], p["m2"], p["v1"], p["v2"], p["e"]
    r1, r2 = 0.1 * m1 ** (1 / 3) / (1 + 0.1 * m1 ** (1 / 3)), 0.1 * m2 ** (1 / 3) / (1 + 0.1 * m2 ** (1 / 3))
    x1, x2 = -0.5 - r1, 0.5 + r2  # 1 m between the surfaces
    notes = []
    closing = v1 - v2
    hit = 1.0 / closing if closing > 0 else None
    if hit is not None and hit > MAX_TIME:
        hit = None
        notes.append(f"they would meet only after {_num(MAX_TIME)} s; stopped")
    elif hit is None:
        notes.append("they never meet: ball 1 is not catching up with ball 2")
    if hit is not None:
        total = m1 * v1 + m2 * v2
        u1 = (total + m2 * e * (v2 - v1)) / (m1 + m2)
        u2 = (total + m1 * e * (v1 - v2)) / (m1 + m2)
    else:
        u1, u2 = v1, v2
    end = min(MAX_TIME, 2 * hit) if hit is not None else 2.0

    def at(t):
        if hit is None or t <= hit:
            return x1 + v1 * t, x2 + v2 * t
        return x1 + v1 * hit + u1 * (t - hit), x2 + v2 * hit + u2 * (t - hit)

    trace = [[_sig(end * i / TRACE_POINTS)] + [_sig(q) for q in at(end * i / TRACE_POINTS)]
             for i in range(TRACE_POINTS + 1)]
    ke = lambda a, b: 0.5 * m1 * a * a + 0.5 * m2 * b * b  # noqa: E731
    measured = {"v1_after": _sig(u1), "v2_after": _sig(u2), "momentum_before": _sig(m1 * v1 + m2 * v2),
                "momentum_after": _sig(m1 * u1 + m2 * u2), "energy_before": _sig(ke(v1, v2)),
                "energy_after": _sig(ke(u1, u2)), "energy_lost": _sig(ke(v1, v2) - ke(u1, u2), 3),
                "collided": hit is not None, "contact_time": _sig(hit)}
    if abs(measured["energy_lost"] or 0.0) < 1e-9 * max(1.0, ke(v1, v2)):
        measured["energy_lost"] = 0.0
    return {"measured": measured, "trace": trace, "trace_axes": ["t s", "x1 m", "x2 m"], "steps": 2,
            "sim_time": _sig(end), "notes": notes, "radii": [r1, r2]}


_RUNNERS = {"throw": _throw, "bounce": _bounce, "pendulum": _pendulum, "slope": _slope, "collide": _collide,
            "spring": _spring}


def run(kind: str, params: dict | None = None) -> dict:
    """Run one experiment. Returns ``kind``, ``params`` (as used, after clamping), ``measured``, ``units``,
    ``trace`` (about 40 sampled rows, columns named in ``trace_axes``), ``steps``, ``sim_time`` and
    ``notes`` (clamping and anything worth knowing)."""
    kind = _kind_of(str(kind or "")) or str(kind)
    if kind not in KINDS:
        return {"kind": kind, "params": {}, "measured": {}, "units": {}, "trace": [], "trace_axes": [],
                "steps": 0, "sim_time": 0.0, "notes": [f"unknown experiment '{kind}'; choose one of "
                                                       f"{', '.join(KINDS)}"], "error": True}
    values, notes = _settle(kind, params)
    out = _RUNNERS[kind](values)
    out["notes"] = notes + out["notes"]
    units = {name: m.unit for name, m in KINDS[kind]["measures"].items()}
    return {"kind": kind, "params": {k: _sig(v, 6) for k, v in values.items()}, "units": units, **out}


# ---------------------------------------------------------------------------- comparing with a prediction

_UNIT_OF = re.compile(rf"({_NUMBER})\s*(m/s²|m/s\^2|m/s2|m/s|kg·m/s|kg m/s|seconds?|secs?|s|meters?|metres?|m|"
                      r"j|joules?|秒|公尺|米|°|deg(?:rees)?)(?![a-z])", re.IGNORECASE)
_UNIT_CLASS = {"m/s²": "acc", "m/s^2": "acc", "m/s2": "acc", "m/s": "vel", "s": "time", "sec": "time",
               "secs": "time", "second": "time", "seconds": "time", "秒": "time", "m": "len", "meter": "len",
               "meters": "len", "metre": "len", "metres": "len", "公尺": "len", "米": "len", "j": "energy",
               "joule": "energy", "joules": "energy", "kg·m/s": "mom", "kg m/s": "mom", "°": "angle",
               "deg": "angle", "degree": "angle", "degrees": "angle"}
_MEASURE_CLASS = {"m": "len", "s": "time", "m/s": "vel", "m/s²": "acc", "J": "energy", "kg·m/s": "mom",
                  "°": "angle"}
_NO_SLIDE = re.compile(r"(won'?t|will not|doesn'?t|does not|not|no|never|isn'?t|cannot|can'?t)\s+(?:\w+\s+){0,2}"
                       r"(slid|move|slip)|stays? (?:put|still|in place|at rest)|remains? (?:at rest|still)|"
                       r"不會滑|不滑|靜止不動|不會動|滑不動", re.IGNORECASE)
_SLIDE = re.compile(r"slid|slip|會滑|滑下|滑動", re.IGNORECASE)


def _normal(text: str) -> str:
    text = text.lower().replace("_", " ").replace("’", "'")
    return re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text)


def compare(prediction_text: str, result: dict) -> dict:
    """Line up what the model predicted with what was measured.

    For each measured quantity the prediction names (by its name or a common phrase, e.g. "range 10.2 m",
    "period: 2.0 s", "it will slide"), gives predicted, measured and the relative error. A number with a
    unit and no name is matched when only one unpredicted quantity has that unit. If the text holds a
    prediction marker ("PREDICTION:", "I predict", "預測"), only what follows it is read. Quantities not
    predicted are listed in ``unmatched``."""
    kind = result.get("kind")
    measured = result.get("measured") or {}
    spec = KINDS.get(kind, {}).get("measures", {})
    text = prediction_text or ""
    cut = _CUT.search(text)
    if cut:  # the whole answer was passed: read only what comes after the prediction marker
        text = text[cut.end():]
    text = _normal(text)
    items, claimed = [], []
    for name, m in spec.items():
        value = measured.get(name)
        if m.unit == "yes/no":
            if _NO_SLIDE.search(text):
                guess = False
            elif _SLIDE.search(text):
                guess = True
            else:
                continue
            items.append({"quantity": name, "predicted": guess, "measured": value, "unit": "",
                          "error": None if value is None else float(guess != value), "right": guess == value})
            continue
        found = None
        for alias in sorted(set((name.replace("_", " "),) + m.aliases), key=len, reverse=True):
            alias = _normal(alias)
            start = "" if not alias[0].isascii() else r"(?<![a-z0-9])"
            pattern = rf"{start}{re.escape(alias)}[^0-9\n+\-]{{0,30}}?({_NUMBER})"
            hit = re.search(pattern, text)
            if hit and not any(a <= hit.start(1) < b for a, b in claimed):
                found = hit
                break
        if found:
            claimed.append((found.start(1), found.end(1)))
            items.append(_item(name, m.unit, float(found.group(1)), value))
    # numbers with a unit but no name: match when the unit is unambiguous among what is left
    done = {i["quantity"] for i in items}
    left = [n for n, m in spec.items() if n not in done and m.unit in _MEASURE_CLASS]
    loose: dict[str, list] = {}
    for hit in _UNIT_OF.finditer(text):
        if any(a <= hit.start(1) < b for a, b in claimed):
            continue
        cls = _UNIT_CLASS.get(hit.group(2).lower())
        if cls:
            loose.setdefault(cls, []).append(float(hit.group(1)))
    for name in list(left):
        cls = _MEASURE_CLASS[spec[name].unit]
        same = [n for n in left if _MEASURE_CLASS[spec[n].unit] == cls]
        if len(same) == 1 and len(loose.get(cls, [])) == 1:
            items.append(_item(name, spec[name].unit, loose[cls][0], measured.get(name)))
    done = {i["quantity"] for i in items}
    unmatched = [n for n in spec if n not in done]
    errors = [i["error"] for i in items if i["error"] is not None]
    lines = []
    for i in items:
        if i["unit"] == "" and isinstance(i["predicted"], bool):
            lines.append(f"{i['quantity']}: predicted {'yes' if i['predicted'] else 'no'}, "
                         f"measured {'yes' if i['measured'] else 'no'}")
        else:
            err = "" if i["error"] is None else f" ({100 * i['error']:.2g}% off)"
            lines.append(f"{i['quantity']}: predicted {_num(i['predicted'])} {i['unit']}, measured "
                         f"{'none' if i['measured'] is None else _num(i['measured'])} {i['unit']}{err}".replace(
                             "  ", " "))
    return {"kind": kind, "items": items, "unmatched": unmatched,
            "mean_error": round(sum(errors) / len(errors), 4) if errors else None,
            "summary": "; ".join(lines) if lines else "no predicted quantity was recognised"}


def _item(name: str, unit: str, predicted: float, value) -> dict:
    if value is None or isinstance(value, (list, bool)):
        error = None
    elif value == 0:
        error = abs(predicted)
    else:
        error = abs(predicted - value) / abs(value)
    return {"quantity": name, "predicted": predicted, "measured": value, "unit": unit,
            "error": None if error is None else round(error, 4)}


# ---------------------------------------------------------------------------- the picture

W, H = 600, 400
FLOOR = 340


def _i(x: float) -> int:
    return int(round(min(5000.0, max(-5000.0, x))))


def _nice(span: float) -> float:
    """A round length (1, 2 or 5 × 10ⁿ) about a fifth of span."""
    if span <= 0:
        return 1.0
    raw = span / 5
    base = 10 ** math.floor(math.log10(raw))
    for f in (1, 2, 5, 10):
        if f * base >= raw:
            return f * base
    return 10 * base


def _scale_bar(x0: int, y: int, length_px: float, colour: str = "#333333") -> list[str]:
    x1 = _i(x0 + length_px)
    return [f"@line {x0} {y} {x1} {y} 3 {colour}", f"@line {x0} {y - 6} {x0} {y + 6} 2 {colour}",
            f"@line {x1} {y - 6} {x1} {y + 6} 2 {colour}"]


def _caption(text: str) -> str:
    return f"@text 12 10 16 #222222 {' '.join(text.split())[:90]}"


def _fmt(x, unit: str = "") -> str:
    if x is None:
        return "-"
    if isinstance(x, bool):
        return "yes" if x else "no"
    return f"{x:.3g}{(' ' + unit) if unit else ''}"


def drawing(kind: str, params: dict | None, result: dict) -> str:
    """The experiment as drawing commands for ``Sight.Render`` (600×400, origin top-left): the floor or
    setup, the path as small dots, a scale bar, and one caption with the key numbers."""
    kind = result.get("kind", kind)
    if kind not in KINDS:
        return "\n".join(["@bg #f4f1ea", _caption(f"no such experiment: {kind}")])
    used = result.get("params") or _settle(kind, params)[0]
    meas = result.get("measured") or {}
    trace = result.get("trace") or []
    return "\n".join(_DRAW[kind](used, meas, trace, result))


def _draw_throw(p, meas, trace, result) -> list[str]:
    xs = [r[0] for r in trace] or [0.0]
    ys = [r[1] for r in trace] or [0.0]
    xmin, xmax = min(0.0, min(xs)), max(1e-3, max(xs))
    ymax = max(1e-3, max(ys), p["height"])
    s = min(500 / (xmax - xmin), (FLOOR - 50) / ymax)
    px = lambda x: 50 + (x - xmin) * s  # noqa: E731
    py = lambda y: FLOOR - y * s  # noqa: E731
    out = ["@bg #e3f2fd", f"@rect 0 {FLOOR} {W} {H - FLOOR} #8d6e4f"]
    if p["height"] > 0:
        out.append(f"@rect {_i(px(0) - 8)} {_i(py(p['height']))} 16 {_i(p['height'] * s)} #9e9e9e")
    for x, y in zip(xs, ys):
        out.append(f"@circle {_i(px(x))} {_i(py(y))} 3 #e65100")
    a = math.radians(p["angle"])
    out.append(f"@line {_i(px(0))} {_i(py(p['height']))} {_i(px(0) + 40 * math.cos(a))} "
               f"{_i(py(p['height']) - 40 * math.sin(a))} 3 #1b5e20")
    out.append(f"@circle {_i(px(xs[-1]))} {_i(py(ys[-1]) - 6)} 6 #1565c0")
    bar = _nice(xmax - xmin)
    out += _scale_bar(50, 375, bar * s, "#ffffff")
    out.append(_caption(f"range {_fmt(meas.get('range'), 'm')}, top {_fmt(meas.get('max_height'), 'm')}, "
                        f"{_fmt(meas.get('flight_time'), 's')}, bar {_fmt(bar, 'm')}"))
    return out


def _draw_bounce(p, meas, trace, result) -> list[str]:
    h, g = p["height"], p["gravity"]
    segments, heights, rest = _bounce_segments(h, p["e"], g)
    end = rest if rest is not None else MAX_TIME
    sx, sy = 520 / max(end, 1e-3), (FLOOR - 50) / h
    starts = [s[0] for s in segments]
    out = ["@bg #f3f6ea", f"@rect 0 {FLOOR} {W} {H - FLOOR} #6d7f4f"]
    tick = _nice(end)
    k = 0
    while k * tick <= end + 1e-9 and k < 60:
        x = _i(40 + k * tick * sx)
        out.append(f"@line {x} {FLOOR} {x} {FLOOR + 8} 2 #ffffff")
        k += 1
    n = 120
    prev = None
    for i in range(n + 1):
        t = end * i / n
        pt = (_i(40 + t * sx), _i(FLOOR - 7 - _bounce_height_at(segments, starts, g, t) * sy))
        if prev:
            out.append(f"@line {prev[0]} {prev[1]} {pt[0]} {pt[1]} 2 #c62828")
        prev = pt
    out.append(f"@circle 40 {_i(FLOOR - 7 - h * sy)} 7 #1565c0")
    out.append(_caption(f"drop {_fmt(h, 'm')}, e {_fmt(p['e'])}: 1st bounce {_fmt(meas.get('first_bounce'), 'm')}, "
                        f"{meas.get('bounces')} bounces, rest {_fmt(meas.get('rest_time'), 's')}; tick {_fmt(tick, 's')}"))
    return out


def _draw_pendulum(p, meas, trace, result) -> list[str]:
    length = p["length"]
    s = 230 / length
    cx, cy = 300, 70
    th = math.radians(p["angle"])
    if p["angle"] > 90:
        s, cy = 150 / length, 200
    out = ["@bg #f5f0fa", f"@rect 220 {cy - 12} 160 12 #5d4037",
           f"@line {cx} {cy} {cx} {_i(cy + length * s)} 1 #bdbdbd"]
    for row in trace:
        out.append(f"@circle {_i(cx + row[1] * s)} {_i(cy - row[2] * s)} 3 #9575cd")
    bx, by = cx + length * math.sin(th) * s, cy + length * math.cos(th) * s
    out += [f"@line {cx} {cy} {_i(bx)} {_i(by)} 2 #424242", f"@circle {_i(bx)} {_i(by)} 12 #4527a0",
            f"@circle {cx} {cy} 4 #212121"]
    bar = _nice(length)
    out += _scale_bar(30, 375, bar * s)
    out.append(_caption(f"L {_fmt(length, 'm')}, start {_fmt(p['angle'])} deg: period {_fmt(meas.get('period'), 's')}, "
                        f"decay {_fmt(meas.get('decay'))} per swing, bar {_fmt(bar, 'm')}"))
    return out


def _draw_slope(p, meas, trace, result) -> list[str]:
    th, length = math.radians(p["angle"]), p["length"]
    run_, rise = length * math.cos(th), length * math.sin(th)
    s = min(480 / max(run_, 1e-6), 260 / max(rise, 1e-6))
    x0, y0 = 60, FLOOR
    top = (x0, y0 - rise * s)
    out = ["@bg #fff8e1", f"@rect 0 {FLOOR} {W} {H - FLOOR} #8d6e4f",
           f"@poly {x0} {y0} {_i(x0 + run_ * s)} {y0} {x0} {_i(top[1])} #bcaaa4"]
    ux, uy = math.cos(th), math.sin(th)  # down the slope, canvas coordinates
    nx, ny = math.sin(th), -math.cos(th)  # out of the surface

    def block(d, colour):
        bx, by = top[0] + ux * d * s, top[1] + uy * d * s
        side = 22
        pts = [(bx, by), (bx + ux * side, by + uy * side), (bx + ux * side + nx * side, by + uy * side + ny * side),
               (bx + nx * side, by + ny * side)]
        return "@poly " + " ".join(f"{_i(a)} {_i(b)}" for a, b in pts) + f" {colour}"

    for row in trace[1:]:
        d = row[1]
        out.append(f"@circle {_i(top[0] + ux * d * s + nx * 4)} {_i(top[1] + uy * d * s + ny * 4)} 3 #ef6c00")
    out.append(block(0.0, "#1565c0"))
    bar = _nice(length)
    out += _scale_bar(420, 375, bar * s, "#ffffff")
    if meas.get("slides"):
        words = (f"slides: a {_fmt(meas.get('acceleration'), 'm/s2')}, bottom in {_fmt(meas.get('time'), 's')} "
                 f"at {_fmt(meas.get('speed'), 'm/s')}")
    else:
        words = "does not slide"
    out.append(_caption(f"{_fmt(p['angle'])} deg, mu_s {_fmt(p['mu_s'])}, mu_k {_fmt(p['mu_k'])}: {words}, "
                        f"bar {_fmt(bar, 'm')}"))
    return out


def _draw_collide(p, meas, trace, result) -> list[str]:
    radii = result.get("radii") or [0.08, 0.08]
    xs = [q for row in trace for q in row[1:]] or [0.0]
    xmin, xmax = min(xs) - 0.3, max(xs) + 0.3
    s = 540 / (xmax - xmin)
    px = lambda x: 30 + (x - xmin) * s  # noqa: E731
    out = ["@bg #eceff1", f"@line 20 100 580 100 2 #607d8b"]
    tmax = max(trace[-1][0], 1e-6) if trace else 1.0
    for row in trace:
        y = _i(120 + 250 * row[0] / tmax)
        out += [f"@circle {_i(px(row[1]))} {y} 3 #c62828", f"@circle {_i(px(row[2]))} {y} 3 #1565c0"]
    if trace:
        out += [f"@circle {_i(px(trace[0][1]))} {_i(100 - radii[0] * s)} {max(4, _i(radii[0] * s))} #c62828",
                f"@circle {_i(px(trace[0][2]))} {_i(100 - radii[1] * s)} {max(4, _i(radii[1] * s))} #1565c0"]
    bar = _nice(xmax - xmin)
    out += _scale_bar(30, 385, bar * s)
    out.append(_caption(f"v1 {_fmt(p['v1'])} to {_fmt(meas.get('v1_after'))}, v2 {_fmt(p['v2'])} to "
                        f"{_fmt(meas.get('v2_after'))} m/s; KE {_fmt(meas.get('energy_before'))} to "
                        f"{_fmt(meas.get('energy_after'))} J; time down, bar {_fmt(bar, 'm')}"))
    return out


def _draw_spring(p, meas, trace, result) -> list[str]:
    x0 = p["stretch"]
    amp = max(abs(x0), 1e-6)
    rest_len = 1.5 * amp + 0.05
    s = 360 / (rest_len + 2 * amp)
    wall = 40
    rest_x = wall + rest_len * s
    bx = rest_x + x0 * s
    out = ["@bg #e8f5e9", f"@rect 20 30 {wall - 20} 110 #6d4c41", f"@rect 20 140 560 6 #a1887f"]
    coils, y = 10, 112
    prev = (wall, y)
    for i in range(1, 2 * coils + 1):
        x = wall + (bx - 20 - wall) * i / (2 * coils)
        pt = (_i(x), y + (-14 if i % 2 else 14) if i < 2 * coils else y)
        out.append(f"@line {prev[0]} {prev[1]} {pt[0]} {pt[1]} 2 #37474f")
        prev = pt
    out += [f"@rect {_i(bx - 20)} 90 40 48 #2e7d32", f"@line {_i(rest_x)} 60 {_i(rest_x)} 150 1 #9e9e9e"]
    tmax = max(trace[-1][0], 1e-6) if trace else 1.0
    out.append("@line 40 270 580 270 1 #9e9e9e")
    for row in trace:
        out.append(f"@circle {_i(40 + 540 * row[0] / tmax)} {_i(270 - 90 * row[1] / amp)} 3 #1b5e20")
    out.append(_caption(f"k {_fmt(p['k'])} N/m, m {_fmt(p['mass'])} kg, pulled {_fmt(x0, 'm')}: period "
                        f"{_fmt(meas.get('period'), 's')}, decay {_fmt(meas.get('decay'))}; below: x over time"))
    return out


_DRAW = {"throw": _draw_throw, "bounce": _draw_bounce, "pendulum": _draw_pendulum, "slope": _draw_slope,
         "collide": _draw_collide, "spring": _draw_spring}


# ---------------------------------------------------------------------------- moving pictures (M35)

def _path_signature(line: str) -> tuple | None:
    """What makes a drawing command one dot or segment of a path: its shape, size and colour."""
    parts = line.split()
    if parts and parts[0] == "@circle" and len(parts) >= 5:
        return ("@circle", parts[3], parts[4])
    if parts and parts[0] == "@line" and len(parts) >= 7:
        return ("@line", parts[5], parts[6])
    return None


def animation(kind: str, params: dict | None, result: dict, frames: int = 40) -> list[str]:
    """The experiment's drawing as ``frames`` drawings in time order (M35): the path (the most repeated dot or
    segment, or several of them, as in a collision) is revealed a little more in each, with a red marker at
    its head, so that Aether can watch the thing move. Everything else stays as in the still drawing."""
    lines = drawing(kind, params, result).splitlines()
    signatures = [_path_signature(line) for line in lines]
    counts: dict[tuple, int] = {}
    for sig in signatures:
        if sig is not None:
            counts[sig] = counts.get(sig, 0) + 1
    if not counts:
        return ["\n".join(lines)]
    most = max(counts.values())
    path = {sig for sig, n in counts.items() if n >= max(8, 0.8 * most)}
    out = []
    for f in range(1, frames + 1):
        shown, seen, heads = [], {}, {}
        for line, sig in zip(lines, signatures):
            if sig in path:
                index = seen[sig] = seen.get(sig, 0) + 1
                if index > math.ceil(counts[sig] * f / frames):
                    continue
                parts = line.split()
                heads[sig] = (parts[3], parts[4]) if sig[0] == "@line" else (parts[1], parts[2])
            shown.append(line)
        shown += [f"@circle {x} {y} 8 #d50000" for x, y in heads.values()]
        out.append("\n".join(shown))
    return out
