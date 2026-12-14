"""The 9B baseline for the seer (12-14): the labelled pictures asked of her sight exactly as M40's Namer asks.

    .venv/bin/python scripts/seer_baseline.py --bin /tmp/x/aether-eyes [--crop namer|set] [--out answers.json]

Same question (namer.py ``QUESTION``), same request (``VisionModel.describe``), same cleaning (``clean_answer``).
``--crop namer`` (the default) gives each picture the crop the Namer itself is given in ``Eyes.flush_names``: the
element's box from its source screen, ``EyesKit.crop`` with its defaults (pad 12, longer side 128), so the Swift
helper is needed (``--bin``: never the daemon's own ``EYES_BIN``). ``--crop set`` gives the set's own 64 px print
crops, the seer's input. One call at a time, a pause between, 30 s timeout, at most ``--limit`` calls: the server
is the live daemon's. Only the model server named by ``--url`` (default ``AETHER_MODEL_URL``) is asked, with no
fallback, so another model never answers for it. Scored with ``scripts/seer_eval.py score <out>``.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SET = ROOT / "tests" / "fixtures" / "seer"
sys.path.insert(0, str(ROOT / "src"))


def namer_crops(binary: Path, labels: list[dict]) -> dict[str, bytes]:
    """{dh: the crop the Namer would be given}, from each picture's source screen."""
    from aether.perception.eyes.eyes import pictured
    from aether.perception.eyes.kit import EyesKit
    from aether.perception.eyes.scene import build_scene
    from aether.perception.eyes.vocab import Vocabulary, plain

    kit = EyesKit(binary=binary)
    kit.ensure()
    want = {item["dh"]: item["source_fixture"] for item in labels}
    out: dict[str, bytes] = {}
    try:
        for rel in sorted(set(want.values())):
            frame = ROOT / "tests" / "fixtures" / rel
            png = frame.read_bytes()
            for e in build_scene(kit.parse_file(frame), "", Vocabulary(None)).elements:
                if want.get(e.dh) == rel and e.dh not in out and pictured(e) and not plain(e.dh, e.extra.get("sd", 99)):
                    out[e.dh] = kit.crop(png, e.box)
    finally:
        kit.close()
    return out


class Recording:
    """The model, keeping its last raw answer (the Namer keeps only the cleaned one)."""

    def __init__(self, inner):
        self.inner, self.raw = inner, None

    def available(self) -> bool:
        return self.inner.available()

    def describe(self, path, question):
        self.raw = None
        self.raw = self.inner.describe(path, question)
        return self.raw


def ask(crops: dict[str, bytes], labels: list[dict], vision, tag: str, pause: float, limit: int) -> list[dict]:
    """Each picture through the Namer, in turn; ``vision`` is the model (``VisionModel`` for one server)."""
    from aether.perception.eyes.namer import Namer

    model = Recording(vision)
    namer = Namer(model=model, timeout=30.0)
    if not namer.available():
        raise SystemExit("the model server has no sight now")
    rows = []
    for item in labels:
        if namer.calls >= limit:
            break
        png = crops.get(item["dh"])
        if png is None:
            continue
        start, name, error = time.monotonic(), None, None
        try:
            name = namer.name(png)
        except Exception as exc:  # noqa: BLE001 - one failed call is a quiet answer, recorded
            error = f"{type(exc).__name__}: {exc}"[:200]
        rows.append({"dh": item["dh"], "file": item["file"], "label": item["label"], "crop": tag, "raw": model.raw,
                     "name": name, "seconds": round(time.monotonic() - start, 3), "error": error})
        print(f"{len(rows):3} {rows[-1]['seconds']:6.2f}s {item['label']!r:16} <- {model.raw!r}", flush=True)
        time.sleep(pause)
    return rows


def main(argv: list[str] | None = None) -> int:
    from aether.config import settings
    from aether.perception.vlm import VisionModel

    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--bin", type=Path, help="where to build and run the eyes' helper (for --crop namer)")
    parser.add_argument("--crop", choices=("namer", "set"), default="namer")
    parser.add_argument("--url", default=settings.MODEL_URL)
    parser.add_argument("--out", type=Path, default=SET / "baseline_9b.json")
    parser.add_argument("--pause", type=float, default=1.0)
    parser.add_argument("--limit", type=int, default=80)
    args = parser.parse_args(argv)
    labels = json.loads((SET / "labels.json").read_text())
    if args.crop == "namer":
        if args.bin is None:
            parser.error("--crop namer needs --bin")
        crops = namer_crops(args.bin, labels)
    else:
        crops = {item["dh"]: (SET / item["file"]).read_bytes() for item in labels}
    rows = ask(crops, labels, VisionModel(url=args.url, timeout=30.0), args.crop, args.pause, args.limit)
    with tempfile.NamedTemporaryFile("w", dir=args.out.parent, delete=False, suffix=".tmp") as tmp:
        tmp.write(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    Path(tmp.name).replace(args.out)
    print(f"{len(rows)} answers -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
