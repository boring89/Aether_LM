#!/usr/bin/env python3
"""M50: films from the world's event log, drawn on the Mac.

The world server draws nothing. A camera of hers records only when it was on and where it stood; this
replays the world from the log (aether/world/replay.py) and draws each frame with the spectator.

    python scripts/world_film.py --fetch                 # copy the G16's log here, then list what was recorded
    python scripts/world_film.py LOGDIR                  # list the recordings in a log
    python scripts/world_film.py LOGDIR --take 2         # film recording 2 into data/world-films/public/
    python scripts/world_film.py LOGDIR --monitor        # the monitor's view: for the user only

Her cameras' films go to ``public/``: they are what she chose to show. The monitor's go to ``private/``,
with the log itself: they are the user's own and are not for showing to anyone else.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aether.world.replay import Replay, frames, load, load_poses  # noqa: E402
from aether.world.rules import load_definition  # noqa: E402

GODOT = Path.home() / "aether-world-godot/Godot.app/Contents/MacOS/Godot"
G16_LOG = ["ych@192.168.0.249:/srv/aether-world/data/world/events-*.jsonl",
           "ych@192.168.0.249:/srv/aether-world/data/world/poses-*.jsonl"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("log", nargs="?", default=str(ROOT / "data/world-log"))
    parser.add_argument("--fetch", action="store_true", help="copy the G16's event log into the log folder first")
    parser.add_argument("--take", type=int, help="the number of the recording to film (from the list)")
    parser.add_argument("--monitor", action="store_true", help="film the monitor's view (private)")
    parser.add_argument("--out", default=str(ROOT / "data/world-films"))
    parser.add_argument("--per-second", type=float, default=2.0, help="frames per world second")
    parser.add_argument("--limit", type=int, default=1200, help="frames at most")
    parser.add_argument("--last", type=float, help="with --monitor: only the last N real seconds of the log")
    parser.add_argument("--godot", default=os.environ.get("AETHER_GODOT", str(GODOT)))
    args = parser.parse_args()
    log = Path(args.log)
    if args.fetch:
        log.mkdir(parents=True, exist_ok=True)
        subprocess.run(["scp", "-q", "-o", "BatchMode=yes", G16_LOG[0], str(log) + "/"], check=True)
        subprocess.run(["scp", "-q", "-o", "BatchMode=yes", G16_LOG[1], str(log) + "/"])  # none before M51
    definition = load_definition()
    events = load(log)
    poses = load_poses(log)
    replay = Replay(definition, events, poses)
    recordings = replay.recordings()
    print(f"{len(events)} events, {time.strftime('%m-%d %H:%M', time.localtime(replay.begin))} to "
          f"{time.strftime('%m-%d %H:%M', time.localtime(replay.end))}")
    for i, r in enumerate(recordings, 1):
        print(f"  {i}. {r['camera']}: {time.strftime('%H:%M:%S', time.localtime(r['start']))}, "
              f"{r['end'] - r['start']:.1f} s ({(r['end'] - r['start']) * definition['time_scale']:.0f} world s), "
              f"at {r['pose']['at']}, yaw {r['pose']['yaw']}")
    if args.monitor:
        recording = replay.recordings(monitor=True)
        recording = [r for r in recording if not r["hers"]][0]
        if args.last:
            recording["start"] = max(recording["start"], recording["end"] - args.last)
        kind = "private"
    elif args.take:
        if not 1 <= args.take <= len(recordings):
            print("no such recording", file=sys.stderr)
            return 2
        recording, kind = recordings[args.take - 1], "public"
    else:
        return 0
    if not Path(args.godot).exists():
        print(f"no Godot at {args.godot} (set AETHER_GODOT or --godot)", file=sys.stderr)
        return 2
    out = Path(args.out) / kind
    out.mkdir(parents=True, exist_ok=True)
    name = f"{recording['camera']}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(recording['start']))}"
    work = Path(tempfile.mkdtemp(prefix="world-film-"))
    try:
        count = 0
        with open(work / "frames.jsonl", "w", encoding="utf-8") as f:
            for frame in frames(definition, events, recording, args.per_second, args.limit, poses):
                f.write(json.dumps(frame, separators=(",", ":")) + "\n")
                count += 1
        (work / "png").mkdir()
        subprocess.run([args.godot, "--path", str(ROOT / "godot/spectator"), "--", "--world",
                        str(ROOT / "godot/world/world.json"), "--film", str(work / "frames.jsonl"),
                        "--out", str(work / "png")], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        made = sorted((work / "png").glob("frame-*.png"))
        if len(made) != count:
            print(f"only {len(made)} of {count} frames were drawn", file=sys.stderr)
            return 1
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            target = out / f"{name}.mp4"
            subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-framerate", "24", "-i", str(work / "png/frame-%05d.png"),
                            "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", str(target)], check=True)
        else:
            target = out / name
            shutil.copytree(work / "png", target, dirs_exist_ok=True)
        shutil.copy(made[len(made) // 2], out / f"{name}.png")
        print(f"{count} frames -> {target}  (still: {out / (name + '.png')})")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
