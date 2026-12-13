"""Record the eyes' measurements of the test screens (M40, 12-13), so the scene tests run without Swift.

    .venv/bin/python scripts/eyes_record.py             # parse every screen; render missing synthetic PNGs
    .venv/bin/python scripts/eyes_record.py --render    # draw the synthetic scenes again first

The real screens (tests/fixtures/screens/*.png) are captures from the G16 workshop VM. The synthetic ones
(tests/fixtures/synthetic/*.txt) are drawn with the vision helper's ``render``: a board, a map, a toolbar of
icon-only buttons and a dialog, for generality beyond one toolkit. Each frame's parse goes to
tests/fixtures/eyes/<name>.json, and the differences between the pairs in PAIRS to diffs.json. Re-run it after
changing eyes.swift (the tests check each recording's version against the helper's).
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aether.perception.eyes.kit import EyesKit  # noqa: E402
from aether.perception.vision import VisionKit  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
SIZES = {"A": (576, 576), "A2": (576, 576), "B": (800, 600), "B2": (800, 600), "C": (640, 160), "D": (480, 320)}
PAIRS = (("mousepad", "mousepad-file-menu"), ("mousepad", "mousepad"), ("mousepad", "mousepad-quit-dialog"),
         ("mousepad", "mousepad-new-tab"), ("mousepad-file-menu", "mousepad-edit-menu"), ("A", "A2"), ("B", "B2"))


def frames() -> dict[str, Path]:
    found = {p.stem: p for p in sorted((FIXTURES / "screens").glob("*.png"))}
    found.update({p.stem: p for p in sorted((FIXTURES / "synthetic").glob("*.png"))})
    return found


def render(again: bool) -> None:
    kit = VisionKit()
    for source in sorted((FIXTURES / "synthetic").glob("*.txt")):
        out = source.with_suffix(".png")
        if out.exists() and not again:
            continue
        lines = [line for line in source.read_text().splitlines() if line and not line.startswith("#")]
        w, h = SIZES[source.stem]
        with tempfile.TemporaryDirectory() as tmp:
            drawn = kit.render("\n".join(lines), Path(tmp) / "scene.png", w, h)
            out.write_bytes(drawn.read_bytes())
        print(f"drew {out.relative_to(ROOT)}")


def main() -> int:
    render("--render" in sys.argv)
    kit = EyesKit()
    out = FIXTURES / "eyes"
    out.mkdir(parents=True, exist_ok=True)
    found = frames()
    for name, path in found.items():
        parsed = kit.parse_file(path)
        (out / f"{name}.json").write_text(json.dumps(parsed, separators=(",", ":"), sort_keys=True) + "\n")
        print(f"{name}: {parsed['ms']['total']} ms, {len(parsed['lines'])} lines, {len(parsed['edges'])} edges, "
              f"{len(parsed['flats'])} flats, {len(parsed['cands'])} candidates")
    diffs = {}
    for a, b in PAIRS:
        done = kit._run("diff", str(found[a]), str(found[b]))
        diffs[f"{a}>{b}"] = done["diff"]
    (out / "diffs.json").write_text(json.dumps(diffs, indent=1, sort_keys=True) + "\n")
    kit.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
