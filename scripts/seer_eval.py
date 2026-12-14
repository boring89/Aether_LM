"""Score an icon namer against the labelled crops (the seer, stage 1, 12-14).

    .venv/bin/python scripts/seer_eval.py score answers.json [--min-score 0.5] [--json]
    .venv/bin/python scripts/seer_eval.py collect --bin /tmp/x/aether-eyes   # needs swiftc; new crops unlabelled

The set (tests/fixtures/seer/labels.json, beside its PNG crops) is every distinct picture M40's eyes would ask a
namer about on the test screens (tests/fixtures/screens: real G16 captures; tests/fixtures/synthetic: drawn
scenes): a pictured element (eyes.py ``pictured``) whose dHash is not ``plain``, de-duplicated by dHash, cropped
by the vocabulary's print recipe (vocab.py ``RECIPE``: its hashed box, pad 4, longer side 64, nearest neighbour).
Each was looked at and given its true short name, or ``unnameable`` (text taken for a picture, a plain drawn
shape). ``group`` is gui (an interface's icon), object (a thing in a drawn scene) or text.

Answers are the seer's own reply (``[{"dh", "name", "score"}]``) or a map ``{dh or file: name or null}``. A name is
compared case-insensitively, without hyphens, a leading "a"/"the" or a trailing "button"/"icon", against the label,
its synonyms (SYNONYMS) and the item's own ``accept`` list. A name given for an unnameable picture is false unless
the item accepts it (a digit read as itself, a shape said as a shape).

- correct rate: right names / nameable pictures (per group; the go bar is on gui);
- false rate: wrong names / names shown (a namer that keeps quiet is not wrong);
- coverage: names shown / pictures.

The go bar (docs/m40.md, the seer): gui correct >= 60% and false <= 15%; beating the 9B baseline and p95 <= 1 s a
crop are measured apart.
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SET = ROOT / "tests" / "fixtures" / "seer"
UNNAMEABLE = "unnameable"
UNLABELLED = "?"
GO_CORRECT = 0.60
GO_FALSE = 0.15

# label -> other names that are as right (12-14: the labels in labels.json; a new label may come with none)
SYNONYMS: dict[str, tuple[str, ...]] = {
    "close": ("x", "exit", "quit", "dismiss", "close window", "cancel", "shut"),
    "minimize": ("minimise", "minimize window", "minimise window", "hide", "iconify", "iconise", "iconize"),
    "maximize": ("maximise", "maximize window", "maximise window", "fullscreen", "full screen", "enlarge", "expand",
                 "zoom window"),
    "unsaved": ("modified", "unsaved changes", "changed", "not saved", "edited", "dirty"),
    "left arrow": ("left", "arrow left", "back", "previous", "prev", "scroll left", "back arrow"),
    "right arrow": ("right", "arrow right", "next", "forward", "scroll right", "forward arrow"),
    "drive": ("disk", "disc", "hard drive", "hard disk", "harddisk", "root", "file system", "filesystem", "storage",
              "computer", "volume"),
    "new folder": ("create folder", "add folder", "folder new", "make folder", "make directory", "new directory",
                   "create directory"),
    "text editor": ("editor", "notepad", "notes", "note", "document editor", "app icon", "application icon",
                    "application", "app", "window menu"),
    "piece": ("game piece", "checker", "checkers piece", "stone", "token", "counter", "man", "draughts piece"),
    "play": ("start", "run", "resume", "go"),
    "stop": ("halt", "end"),
    "record": ("rec", "start recording", "recording"),
    "add": ("plus", "new", "create", "plus sign", "add new", "insert"),
    "search": ("find", "magnifier", "magnifying glass", "look up", "lookup", "loupe"),
    "info": ("information", "about", "details", "i"),
    "coin": ("gold", "gold coin", "money", "coins"),
}
ARTICLE = re.compile(r"^(?:a|an|the)\s+")
SUFFIX = re.compile(r"\s+(?:button|icon|sign|symbol)$")


def norm(name) -> str:
    """A name as compared: lowercase, punctuation and hyphens as spaces, no leading article or trailing "button"."""
    text = re.sub(r"[-_/]", " ", str(name or "").lower())
    text = " ".join(re.sub(r"[^a-z0-9 ]", " ", text).split())
    text = ARTICLE.sub("", text)
    text = SUFFIX.sub("", text)
    return text


def right_names(item: dict) -> set[str]:
    label = item.get("label", "")
    names = {norm(n) for n in item.get("accept") or ()}
    if label not in (UNNAMEABLE, UNLABELLED):
        names |= {norm(label)} | {norm(n) for n in SYNONYMS.get(label, ())}
    names.discard("")
    return names


def load_labels(path: Path = SET / "labels.json") -> list[dict]:
    return json.loads(Path(path).read_text())


def answers_by_key(raw, min_score: float | None = None) -> dict[str, str]:
    """{dh or file: name} from the seer's reply list or a plain map; a name scored under ``min_score`` is not shown."""
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        raw = [{"dh": k, "name": v} for k, v in raw.items()]
    for row in raw or ():
        if not isinstance(row, dict):
            continue
        key = row.get("dh") or row.get("file")
        name = row.get("name")
        if not key or not name or not norm(name):
            continue
        score = row.get("score")
        if min_score is not None and isinstance(score, (int, float)) and score < min_score:
            continue
        out[str(key)] = str(name)
    return out


def _rates(rows: list[dict]) -> dict:
    nameable = [r for r in rows if r["nameable"]]
    shown = [r for r in rows if r["answer"] is not None]
    right = sum(1 for r in rows if r["verdict"] == "right")
    false = sum(1 for r in rows if r["verdict"] == "false")
    return {"pictures": len(rows), "nameable": len(nameable), "shown": len(shown), "right": right, "false": false,
            "correct_rate": right / len(nameable) if nameable else None,
            "false_rate": false / len(shown) if shown else None,
            "coverage": len(shown) / len(rows) if rows else None}


def score(labels: list[dict], answers: dict[str, str]) -> dict:
    """Each picture's verdict (right, false, accepted: a tolerated name for an unnameable one, quiet) and the rates,
    in all and by group."""
    rows = []
    for item in labels:
        if item.get("label") == UNLABELLED:
            continue
        answer = answers.get(item["dh"], answers.get(item["file"]))
        nameable = item["label"] != UNNAMEABLE
        if answer is None:
            verdict = "quiet"
        elif norm(answer) in right_names(item):
            verdict = "right" if nameable else "accepted"
        else:
            verdict = "false"
        rows.append({"file": item["file"], "dh": item["dh"], "label": item["label"], "group": item.get("group", ""),
                     "answer": answer, "nameable": nameable, "verdict": verdict})
    groups = sorted({r["group"] for r in rows})
    out = {"all": _rates(rows), "groups": {g: _rates([r for r in rows if r["group"] == g]) for g in groups},
           "rows": rows}
    gui = out["groups"].get("gui", out["all"])
    out["go"] = bool(gui["correct_rate"] is not None and gui["correct_rate"] >= GO_CORRECT
                     and (out["all"]["false_rate"] or 0.0) <= GO_FALSE)
    return out


def _pct(v) -> str:
    return "  -  " if v is None else f"{100 * v:4.0f}%"


def report(result: dict) -> str:
    lines = [f"{'':8} {'pics':>4} {'named':>5} {'right':>5} {'false':>5}  correct  false  coverage"]
    for name, r in [("all", result["all"]), *result["groups"].items()]:
        lines.append(f"{name:8} {r['pictures']:4} {r['shown']:5} {r['right']:5} {r['false']:5}   "
                     f"{_pct(r['correct_rate'])}  {_pct(r['false_rate'])}   {_pct(r['coverage'])}")
    lines.append("")
    for r in result["rows"]:
        if r["verdict"] == "false" or (r["verdict"] == "quiet" and r["nameable"]):
            lines.append(f"  {r['verdict']:6} {r['file']}  {r['label']!r} <- {r['answer']!r}")
    lines.append(f"\ngo bar (gui correct >= {GO_CORRECT:.0%}, false <= {GO_FALSE:.0%}): "
                 f"{'met' if result['go'] else 'not met'}")
    return "\n".join(lines)


# --- collecting (needs the eyes' Swift helper) ---

def collect(binary: Path) -> int:
    """Run the eyes over the test screens and add every picture not in the set yet, labelled "?" (to be looked at
    and named by a person); report the set's pictures no screen shows any more."""
    sys.path.insert(0, str(ROOT / "src"))
    from aether.perception.eyes.eyes import pictured
    from aether.perception.eyes.kit import EyesKit
    from aether.perception.eyes.scene import build_scene
    from aether.perception.eyes.vocab import RECIPE, Vocabulary, plain

    kit = EyesKit(binary=binary)   # never the daemon's own helper (settings.EYES_BIN)
    kit.ensure()
    labels = load_labels() if (SET / "labels.json").exists() else []
    known = {item["dh"] for item in labels}
    fixtures = ROOT / "tests" / "fixtures"
    frames = sorted((fixtures / "screens").glob("*.png")) + sorted((fixtures / "synthetic").glob("*.png"))
    found: set[str] = set()
    added = 0
    try:
        for frame in frames:
            png = frame.read_bytes()
            scene = build_scene(kit.parse_file(frame), "", Vocabulary(None))
            for e in scene.elements:
                sd = e.extra.get("sd", 99)
                if not pictured(e) or plain(e.dh, sd):
                    continue
                found.add(e.dh)
                if e.dh in known:
                    continue
                box = e.extra.get("pbox") or e.box
                crop = kit.crop(png, box, pad=RECIPE["pad"], side=RECIPE["side"])
                (SET / f"{e.dh}.png").write_bytes(crop)
                w, h = struct.unpack(">II", crop[16:24])
                labels.append({"file": f"{e.dh}.png", "dh": e.dh, "label": UNLABELLED,
                               "source_fixture": f"{frame.parent.name}/{frame.name}", "note": "", "group": "",
                               "box": list(box), "size": [w, h], "kind": e.kind, "look": e.extra.get("look", "")})
                known.add(e.dh)
                added += 1
    finally:
        kit.close()
    SET.mkdir(parents=True, exist_ok=True)
    (SET / "labels.json").write_text(json.dumps(labels, indent=1, ensure_ascii=False) + "\n")
    gone = sorted(known - found)
    print(f"{added} new pictures (labelled {UNLABELLED!r}); {len(gone)} in the set no screen shows now"
          + (": " + ", ".join(gone) if gone else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("score", help="score a namer's answers")
    s.add_argument("answers", type=Path)
    s.add_argument("--labels", type=Path, default=SET / "labels.json")
    s.add_argument("--min-score", type=float, default=None, help="names scored under this are not shown")
    s.add_argument("--json", action="store_true")
    c = sub.add_parser("collect", help="add new pictures from the test screens, unlabelled")
    c.add_argument("--bin", type=Path, required=True, help="where to build and run the eyes' helper")
    args = parser.parse_args(argv)
    if args.verb == "collect":
        return collect(args.bin)
    result = score(load_labels(args.labels), answers_by_key(json.loads(args.answers.read_text()), args.min_score))
    print(json.dumps(result, indent=1) if args.json else report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
