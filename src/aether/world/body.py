"""M49: her body's physics, small and exactly repeatable.

Two joints' worth of skill: an arm that throws (shoulder) and ankles that balance. Each skill has a controller,
which is a handful of numbers; a try is a simulation at 100 ticks a second in which the controller reads the
body's numbers (joint angle and speed, grip force, where the weight is on the foot) and sets a torque.
Practice is tries with changed numbers, keeping what did better. None of it asks a model anything.

What a try gives back is numbers and flags only (see docs/m49.md: touch and impacts are data for the
controller, never a feeling, and nothing here reaches mood, needs or reward).

The same code is in godot/world/body.gd. To stay the same to the last digit on every machine it uses only
+ - * / and sqrt: its own sine and cosine, and its own random numbers.
"""

from __future__ import annotations

import math

G = 9.8
DT = 0.01
EVALS = 3      # tries per candidate in practice, with the same disturbances for every candidate
STEP = 0.15    # how far practice moves a number, as a share of its range


def mix(seed: int, a: int, b: int, c: int) -> float:
    """A number in [-1, 1) from four integers; the same integer mix as the weather's."""
    x = (seed * 7919 + a * 104729 + b * 1299709 + c * 15485863) & 0xFFFFFFFF
    for _ in range(2):
        x ^= x >> 16
        x = (x * 0x45D9F3B) & 0xFFFFFFFF
    x ^= x >> 16
    return x / 2147483648.0 - 1.0


def sin_(x: float) -> float:
    x2 = x * x
    return x * (1.0 - x2 / 6.0 * (1.0 - x2 / 20.0 * (1.0 - x2 / 42.0 * (1.0 - x2 / 72.0 * (1.0 - x2 / 110.0 * (
        1.0 - x2 / 156.0))))))


def cos_(x: float) -> float:
    x2 = x * x
    return 1.0 - x2 / 2.0 * (1.0 - x2 / 12.0 * (1.0 - x2 / 30.0 * (1.0 - x2 / 56.0 * (1.0 - x2 / 90.0 * (
        1.0 - x2 / 132.0)))))


def clip(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def r4(x: float) -> float:
    return math.floor(x * 10000.0 + 0.5) / 10000.0


def defaults(spec: dict) -> dict:
    return {name: float(spec["params"][name][2]) for name in sorted(spec["params"])}


def throw(body: dict, params: dict, mass: float, grip: float, distance: float, seed: int, trial: int) -> dict:
    """One throw. The arm is one link from the shoulder; its angle is from straight up, forward positive.
    The controller: start at ``wind`` (behind), swing at ``gain * sqrt(distance)`` rad/s, open the hand at
    ``release``. Each tick it reads the angle, the speed and the grip force; the hand opens by itself when
    the force is more than the grip can hold (the thing slips)."""
    arm = float(body["arm"])
    inertia = float(body["arm_inertia"]) + mass * arm * arm
    alpha = float(body["shoulder_torque"]) / inertia
    wanted = clip(params["gain"] * math.sqrt(distance), 0.0, float(body["shoulder_speed"]))
    wanted *= 1.0 + 0.03 * mix(seed, trial, 1, 3)
    release = params["release"] + 0.05 * mix(seed, trial, 2, 3)
    angle = params["wind"]
    speed = 0.0
    ticks = 0
    peak = 0.0
    slipped = False
    while True:
        ticks += 1
        if speed < wanted:
            speed = min(wanted, speed + alpha * DT)
        angle += speed * DT
        force = mass * (speed * speed * arm + G)
        if force > peak:
            peak = force
        if force > grip:
            slipped = True
            break
        if angle >= release or ticks >= 400:
            break
    vx = arm * speed * cos_(angle)
    vy = -arm * speed * sin_(angle)
    x0 = arm * sin_(angle)
    y0 = float(body["shoulder_height"]) + arm * cos_(angle)
    flight = (vy + math.sqrt(vy * vy + 2.0 * G * y0)) / G
    landed = x0 + vx * flight
    down = vy - G * flight
    return {"distance": landed, "aside": landed * 0.03 * mix(seed, trial, 3, 3), "ticks": ticks,
            "release_angle": angle, "release_speed": arm * speed, "grip_peak": peak, "slipped": slipped,
            "landing_impulse": mass * math.sqrt(vx * vx + down * down), "score": -abs(landed - distance)}


def balance(body: dict, spec: dict, params: dict, wind: float, seed: int, trial: int) -> dict:
    """One try at standing on something narrow: a pole on a hinge at the ankle. The controller reads the lean
    and its speed as they were ``delay`` ticks ago and sets the ankle torque: ``-(kp * (lean - bias) + kd *
    speed)``, never more than the foot's width allows. A small push comes every second."""
    h = float(body["centre_height"])
    m = float(body["mass"])
    limit = m * G * float(spec["half_foot"])
    delay = int(spec["delay_ticks"])
    total = int(float(spec["seconds"]) / DT)
    theta, omega = 0.0, 0.0
    past = [(0.0, 0.0)] * delay
    edge = 0
    effort = 0.0
    fell = False
    ticks = 0
    for i in range(total):
        if i % 100 == 0:
            omega += float(spec["push"]) * (1.0 + wind) * mix(seed, trial, i // 100, 5)
        sensed = past[i % delay]
        past[i % delay] = (theta, omega)
        torque = -(params["kp"] * (sensed[0] - params["bias"]) + params["kd"] * sensed[1])
        if torque > limit:
            torque, edge = limit, edge + 1
        elif torque < -limit:
            torque, edge = -limit, edge + 1
        effort += abs(torque) * DT
        omega += (G / h * (theta - theta * theta * theta / 6.0) + torque / (m * h * h)) * DT
        theta += omega * DT
        ticks = i + 1
        if abs(theta) > float(spec["fall_angle"]):
            fell = True
            break
    seconds = ticks * DT
    impulse = m * h * abs(omega) if fell else 0.0
    return {"seconds": seconds, "fell": fell, "edge_ticks": edge, "effort": effort, "lean": theta,
            "step_impulse": impulse, "over_limit": impulse > float(body["impulse_limit"]), "score": seconds}


def practise(spec: dict, params: dict, tries: int, seed: int, done: int, one) -> dict:
    """``tries`` tries at changed numbers, keeping what did better on the same ``EVALS`` disturbances.
    ``one(params, trial)`` runs one try. Returns the numbers kept and what happened on the way."""
    names = sorted(spec["params"])
    flags = {"slipped": 0, "fell": 0, "over_limit": 0}

    def mean(p: dict) -> float:
        total = 0.0
        for k in range(EVALS):
            result = one(p, k)
            total += result["score"]
            for flag in flags:
                if result.get(flag):
                    flags[flag] += 1
        return r4(total / EVALS)

    best = mean(params)
    first = best
    kept = 0
    for i in range(tries):
        candidate = {}
        for j, name in enumerate(names):
            lo, hi = float(spec["params"][name][0]), float(spec["params"][name][1])
            candidate[name] = r4(clip(params[name] + STEP * (hi - lo) * mix(seed, done + i, j, 7), lo, hi))
        score = mean(candidate)
        if score > best:
            params, best, kept = candidate, score, kept + 1
    return {"params": params, "first": first, "best": best, "kept": kept, "flags": flags}
