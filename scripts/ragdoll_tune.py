"""M51: tune the ragdoll's walking numbers by trying them in Godot, headless, many at once.

    python scripts/ragdoll_tune.py --rounds 30 --out godot/world/gait.json

Each candidate walks to a few goals (straight, turning, with a push); the score is how close she got, how
soon, and whether she stayed up. A simple evolution: keep the best, try changes around it. The same kind
of practice as M49's, run by the developer once to give her body a working start.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import math
import random
import subprocess
from pathlib import Path

GODOT = Path.home() / "aether-world-godot/Godot.app/Contents/MacOS/Godot"
WORLD = Path(__file__).resolve().parent.parent / "godot" / "world"
RANGES = {
    "step": (0.22, 0.45), "early": (0.3, 0.8), "hip": (0.1, 0.8), "hip_late": (-0.2, 0.5), "knee": (-1.6, -0.3),
    "ankle": (-0.3, 0.6), "cd": (0.0, 1.2), "cv": (0.0, 0.8), "cd_side": (0.0, 1.2), "cv_side": (0.0, 0.8),
    "width": (-0.05, 0.15), "lean": (-0.1, 0.25), "stance_knee": (-0.3, 0.0), "stance_ankle": (-0.3, 0.3), "turn": (0.3, 2.0), "slow": (0.0, 1.0), "stop_cd": (0.0, 1.5), "stop_cv": (0.0, 1.5),
    "k_pace": (0.0, 0.5), "torso_kp": (300.0, 1500.0), "torso_kd": (20.0, 150.0),
}
SUPPORT_COST = 0.006  # per N·m·s of help: she should stand on her own as far as she can
# eight directions, twice with a shove, twice more behind her; every other one on a ground of triangles like
# the world's land (it walks differently from a flat box)
TRIALS = [{"goal": [round(10 * math.sin(a * math.pi / 4), 2), round(-10 * math.cos(a * math.pi / 4), 2)]}
          for a in range(8)] + [{"goal": [0, -10], "push": 50}, {"goal": [0, -10], "push": -50},
                                {"goal": [3, 10]}, {"goal": [-4, 9]}]
# and twice the way the world asks: straight on to a second goal on arriving, and after getting up
TRIALS += [{"goal": [0, -6], "then": [5, -3]}, {"goal": [-4, -8], "lie": True}]
for i, trial in enumerate(TRIALS):
    if i % 2 == 0:
        trial["ground"] = "mesh"


def run(params: dict, trial: dict) -> float:
    arg = json.dumps({**params, **trial})
    out = subprocess.run([str(GODOT), "--headless", "--path", str(WORLD), "--fixed-fps", "120", "--script",
                          "res://tools/ragdoll_try.gd", "--", "score", arg], capture_output=True, text=True,
                         timeout=60).stdout
    line = next((l for l in out.splitlines() if l.startswith("SCORE")), None)
    if line is None:
        return -50.0
    _, x, z, fell, t, support = line.split()
    gx, gz = trial.get("then", trial["goal"])
    start = math.hypot(*trial["goal"]) + math.hypot(gx - trial["goal"][0], gz - trial["goal"][1])
    left = math.hypot(float(x) - gx, float(z) - gz)
    score = start - left
    if int(fell):
        score -= 10.0
    else:
        score += max(0.0, 16.0 - float(t)) * 0.3
    return score - float(support) * SUPPORT_COST


def evaluate(pool, params: dict) -> float:
    return sum(pool.map(lambda tr: run(params, tr), TRIALS)) / len(TRIALS)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--children", type=int, default=8)
    ap.add_argument("--start", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--only", default="", help="change only these numbers (comma separated)")
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    only = set(filter(None, a.only.split(",")))
    best = json.loads(a.start.read_text()) if a.start and a.start.exists() else {
        "step": 0.32, "early": 0.5, "hip": 0.42, "hip_late": 0.1, "knee": -1.0, "ankle": 0.25, "cd": 0.55, "cv": 0.25,
        "cd_side": 0.6, "cv_side": 0.2, "width": 0.05, "lean": 0.06, "stance_knee": -0.08, "stance_ankle": 0.0, "turn": 1.0, "slow": 0.3, "stop_cd": 0.8, "stop_cv": 0.5, "pace": 1.1, "k_pace": 0.1, "torso_kp": 900.0, "torso_kd": 80.0}
    with cf.ThreadPoolExecutor(max_workers=10) as pool:
        best_score = evaluate(pool, best)
        print(f"start {best_score:.2f}", flush=True)
        sigma, stuck = 0.15, 0
        for r in range(a.rounds):
            kids = []
            for _ in range(a.children):
                kid = {}
                for k, (lo, hi) in RANGES.items():
                    if only and k not in only:
                        kid[k] = best[k]
                        continue
                    v = best[k] + rnd.gauss(0, sigma) * (hi - lo)
                    kid[k] = round(min(hi, max(lo, v)), 3)
                kids.append(kid)
            scores = list(cf.ThreadPoolExecutor(max_workers=1).map(lambda k: evaluate(pool, k), kids))
            i = max(range(len(kids)), key=lambda i: scores[i])
            if scores[i] > best_score:
                best, best_score = kids[i], scores[i]
                a.out.write_text(json.dumps(best, indent=1) + "\n")
                stuck = 0
            else:
                sigma = max(0.03, sigma * 0.85)
                stuck += 1
                if stuck >= 6:  # look further afield again
                    sigma, stuck = 0.15, 0
            print(f"round {r + 1}: best {best_score:.2f} (this round {max(scores):.2f}, sigma {sigma:.2f})", flush=True)
    print(json.dumps(best))


if __name__ == "__main__":
    main()
