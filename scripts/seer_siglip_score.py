"""Score the SigLIP2 zero-shot namer's run (deploy/seer/siglip_run.py) as round 1 was scored (M41 round 2, arm A, 12-14).

    .venv/bin/python scripts/seer_siglip_score.py run.json [--min-prob 0.5] [--json]

The answer for a crop is its best entry if that is not a reject entry and its probability is >= ``--min-prob``
(the rule fixed in deploy/seer/siglip_words.json before scoring), otherwise no name. Also: the whole sweep of
min_prob (0.00..0.99) and of the top-1 - top-2 margin, and a leave-one-out min_prob (for each crop, the min_prob
that maximises right - (0.85/0.15) * false on the other crops, ties to the lowest), every one scored by
scripts/seer_eval.py with its synonym table untouched.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seer_eval  # noqa: E402

STEPS = [i / 100 for i in range(100)]
PENALTY = (1 - seer_eval.GO_FALSE) / seer_eval.GO_FALSE   # one false name costs as much as 5.67 right ones


def answer(top: list[dict], min_prob: float = 0.0, min_margin: float = 0.0) -> str | None:
    """The namer's name for one crop's top list, or None."""
    if not top or top[0].get("reject"):
        return None
    margin = top[0]["prob"] - (top[1]["prob"] if len(top) > 1 else 0.0)
    if top[0]["prob"] < min_prob or margin < min_margin:
        return None
    return top[0]["word"]


def answers(run: dict, min_prob: float = 0.0, min_margin: float = 0.0) -> dict[str, str]:
    out = {}
    for file, top in run["crops"].items():
        name = answer(top, min_prob, min_margin)
        if name is not None:
            out[file] = name
    return out


def utility(result: dict) -> float:
    a = result["all"]
    return a["right"] - PENALTY * a["false"]


def summary(result: dict) -> dict:
    gui, a = result["groups"].get("gui", result["all"]), result["all"]
    return {"gui_right": gui["right"], "gui_nameable": gui["nameable"], "gui_correct": gui["correct_rate"],
            "gui_shown": gui["shown"], "gui_false": gui["false"], "all_shown": a["shown"], "all_false": a["false"],
            "all_right": a["right"], "false_rate": a["false_rate"], "coverage": a["coverage"], "go": result["go"]}


def sweep(labels: list[dict], run: dict, key: str) -> list[dict]:
    rows = []
    for s in STEPS:
        res = seer_eval.score(labels, answers(run, **{key: s}))
        rows.append({key: s, **summary(res)})
    return rows


def leave_one_out(labels: list[dict], run: dict) -> dict:
    """Each crop answered at the min_prob that does best on the other crops; then all of them scored together."""
    picked, out = {}, {}
    scored = [i for i in labels if i.get("label") != seer_eval.UNLABELLED]
    for item in scored:
        rest = [i for i in scored if i is not item]
        best = max(STEPS, key=lambda s: (utility(seer_eval.score(rest, answers(run, min_prob=s))), -s))
        picked[item["file"]] = best
        name = answer(run["crops"].get(item["file"], []), min_prob=best)
        if name is not None:
            out[item["file"]] = name
    res = seer_eval.score(labels, out)
    vals = sorted(picked.values())
    return {"min_prob_picked": {"min": vals[0], "median": vals[len(vals) // 2], "max": vals[-1]},
            **summary(res), "answers": out}


def evaluate(labels: list[dict], run: dict, min_prob: float) -> dict:
    fixed = seer_eval.score(labels, answers(run, min_prob=min_prob))
    best = max(sweep(labels, run, "min_prob"), key=lambda r: (r["gui_correct"] or 0) if (r["false_rate"] or 0)
               <= seer_eval.GO_FALSE else -1)
    return {"fixed": {"min_prob": min_prob, **summary(fixed)}, "fixed_result": fixed,
            "top1_always": summary(seer_eval.score(labels, answers(run))),
            "best_gui_with_false_le_15": best,
            "loo": leave_one_out(labels, run),
            "sweep_min_prob": sweep(labels, run, "min_prob"),
            "sweep_margin": sweep(labels, run, "min_margin")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--labels", type=Path, default=seer_eval.SET / "labels.json")
    ap.add_argument("--min-prob", type=float, default=0.5)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    out = evaluate(seer_eval.load_labels(args.labels), json.loads(args.run.read_text()), args.min_prob)
    if args.json:
        print(json.dumps(out, indent=1))
        return 0
    print(seer_eval.report(out["fixed_result"]))
    for k in ("top1_always", "best_gui_with_false_le_15", "loo"):
        print(k, {x: y for x, y in out[k].items() if x != "answers"})
    print("min_prob  gui right  shown  false  false%")
    for r in out["sweep_min_prob"][::5]:
        print(f"  {r['min_prob']:.2f}    {r['gui_right']:2}/{r['gui_nameable']}    {r['all_shown']:3}   {r['all_false']:3}  "
              f"{seer_eval._pct(r['false_rate'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
