"""The seer's answers on the labelled set, for the go decision (M41, 12-14).

    .venv/bin/python scripts/seer_ask.py [--socket PATH] [--forward] [--out answers.json]
    .venv/bin/python scripts/seer_eval.py score answers.json

Every crop of tests/fixtures/seer goes to the seer one at a time (so each call's time is one crop's), through the
client the eyes use (``SeerClient``, here with a 30 s timeout and no rest), over the socket at ``--socket``
(default ``AETHER_SEER_SOCKET``); ``--forward`` makes the ssh forward first, as the daemon would. ``name`` in the
output is what the view would say (``clean_hint``: no article, no "button", at most three plain words); ``raw`` is
the seer's own caption, scored with ``--raw``. It prints p50 and p95 seconds a crop; the go bar is p95 <= 1 s.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SET = ROOT / "tests" / "fixtures" / "seer"
sys.path.insert(0, str(ROOT / "src"))


def main(argv: list[str] | None = None) -> int:
    from aether.config import settings
    from aether.perception.eyes.seer import SeerClient, SeerError, SeerTunnel, clean_hint

    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--socket", type=Path, default=settings.SEER_SOCKET)
    parser.add_argument("--forward", action="store_true", help="make the ssh forward (AETHER_SEER_HOST) first")
    parser.add_argument("--out", type=Path, default=SET / "seer_answers.json")
    parser.add_argument("--raw", action="store_true", help="write the seer's own captions as the names")
    args = parser.parse_args(argv)
    tunnel = None
    if args.forward:
        tunnel = SeerTunnel(settings.SEER_HOST, settings.SEER_KEY, settings.SEER_KNOWN_HOSTS, args.socket,
                            settings.SEER_REMOTE_SOCKET)
        tunnel.ensure()
        for _ in range(40):
            if tunnel.ensure():
                break
            time.sleep(0.5)
        else:
            tunnel.stop()
            raise SystemExit("the forward did not come up")
    client = SeerClient(args.socket, timeout=30.0, fails=10 ** 6)
    try:
        health = client.health()
        print(f"seer: {health}")
        if health.get("state") != "ready":
            raise SystemExit("the seer is not ready")
        labels = json.loads((SET / "labels.json").read_text())
        rows, times = [], []
        for item in labels:
            png = (SET / item["file"]).read_bytes()
            start = time.perf_counter()
            try:
                raw, score = client.name([(item["dh"], png)])[item["dh"]]
            except SeerError as exc:
                raw, score = None, 0.0
                print(f"  {item['file']}: {exc}")
            times.append(time.perf_counter() - start)
            name = raw if args.raw else (clean_hint(raw) if raw else None)
            rows.append({"dh": item["dh"], "file": item["file"], "label": item["label"], "raw": raw, "name": name,
                         "score": score, "seconds": round(times[-1], 4)})
            print(f"{times[-1]:6.3f}s {item['label']!r:16} <- {raw!r} ({score:.2f})", flush=True)
    finally:
        if tunnel is not None:
            tunnel.stop()
    args.out.write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    ordered = sorted(times)
    p95 = ordered[max(0, int(round(0.95 * len(ordered))) - 1)]
    print(f"{len(rows)} answers -> {args.out}; p50 {statistics.median(ordered):.3f} s, p95 {p95:.3f} s a crop "
          f"({'within' if p95 <= 1.0 else 'over'} the 1 s bar)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
