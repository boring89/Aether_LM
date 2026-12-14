"""Score the Qwen3-VL-2B namer's run (deploy/seer/qwen3vl_run.py) as round 1 was scored (M41 round 2, arm B, 12-14).

    .venv/bin/python scripts/seer_qwen3vl_score.py run.json [--json]

Each prompt's raw answers are cleaned by M40's Namer (namer.py ``clean_answer``: an answer it rejects is no name),
then scored by scripts/seer_eval.py with its synonym table untouched. The primary prompt (fixed in
deploy/seer/qwen3vl_prompts.json before any crop was asked) is the arm's result; the others are reported beside it.
Per crop: the label, each prompt's raw and cleaned answer and verdict, and the 9B's, Florence's (round 1) and
SigLIP2's (arm A) names from their fixtures.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import seer_eval  # noqa: E402
from aether.perception.eyes.namer import QUESTION, clean_answer  # noqa: E402

PROMPTS = ROOT / "deploy" / "seer" / "qwen3vl_prompts.json"


def cleaned(rows: dict[str, dict]) -> dict[str, str]:
    """{file: name} of the answers the Namer would keep."""
    out = {}
    for file, row in rows.items():
        name = clean_answer(row.get("raw"))
        if name is not None:
            out[file] = name
    return out


def summary(result: dict) -> dict:
    gui, a = result["groups"].get("gui", result["all"]), result["all"]
    text = result["groups"].get("text", {})
    obj = result["groups"].get("object", {})
    return {"gui_right": gui["right"], "gui_nameable": gui["nameable"], "gui_correct": gui["correct_rate"],
            "gui_shown": gui["shown"], "gui_false": gui["false"], "all_shown": a["shown"], "all_false": a["false"],
            "all_right": a["right"], "false_rate": a["false_rate"], "coverage": a["coverage"],
            "object_right": obj.get("right"), "object_nameable": obj.get("nameable"),
            "text_false": text.get("false"), "text_pictures": text.get("pictures"), "go": result["go"]}


def others() -> dict[str, dict]:
    """{file: {nine_b, florence, siglip}} names from the earlier fixtures (absent ones as None)."""
    fx = seer_eval.SET
    out: dict[str, dict] = {}
    for row in json.loads((fx / "baseline_9b.json").read_text()):
        out.setdefault(row["file"], {})["nine_b"] = row.get("name")
    for row in json.loads((fx / "seer_igpu.json").read_text())["crops"]:
        out.setdefault(row["file"], {})["florence"] = row.get("seer_name")
    for row in json.loads((fx / "siglip2_igpu.json").read_text())["crops"]:
        out.setdefault(row["file"], {})["siglip"] = row.get("answer")
    return out


def evaluate(labels: list[dict], run: dict, spec: dict) -> dict:
    if spec["prompts"]["namer"] != QUESTION:
        raise SystemExit("the prompts file's namer question is not namer.py's QUESTION")
    results = {key: seer_eval.score(labels, cleaned(rows)) for key, rows in run["answers"].items()}
    prev = others()
    crops = []
    for item in labels:
        if item.get("label") == seer_eval.UNLABELLED:
            continue
        row = {"file": item["file"], "dh": item["dh"], "group": item.get("group", ""), "label": item["label"]}
        for key, res in results.items():
            v = next(r for r in res["rows"] if r["file"] == item["file"])
            row[key] = {"raw": run["answers"][key][item["file"]]["raw"], "name": v["answer"], "verdict": v["verdict"]}
        row.update({k: prev.get(item["file"], {}).get(k) for k in ("nine_b", "florence", "siglip")})
        crops.append(row)
    return {"primary": spec["primary"], "summary": {k: summary(r) for k, r in results.items()},
            "results": results, "crops": crops}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--labels", type=Path, default=seer_eval.SET / "labels.json")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    spec = json.loads(PROMPTS.read_text())
    out = evaluate(seer_eval.load_labels(args.labels), json.loads(args.run.read_text()), spec)
    if args.json:
        print(json.dumps({k: v for k, v in out.items() if k != "results"}, indent=1))
        return 0
    for key, res in out["results"].items():
        print(f"== {key}{' (primary)' if key == out['primary'] else ''}")
        print(seer_eval.report(res))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
