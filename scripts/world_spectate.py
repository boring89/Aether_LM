#!/usr/bin/env python3
"""M47: open the spectator window on Aether's world (the Mac, for the user).

    python scripts/world_spectate.py                      # the world on the G16, through its own key
    python scripts/world_spectate.py tcp:127.0.0.1:7471   # a world on this machine
    python scripts/world_spectate.py --view follow        # start behind her instead of over the meadow
    python scripts/world_spectate.py --view monitor       # the user's monitor; --view cam-1: through her camera
    python scripts/world_spectate.py --shot out.png       # draw a few seconds, save a picture, quit

It starts the gate (a loopback port that only lets a watcher watch, see aether/world/spectate.py) and the
Godot window, and ends when the window is closed. It changes nothing in the world.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aether.world.spectate import Gate, upstream_for  # noqa: E402

GODOT = Path.home() / "aether-world-godot/Godot.app/Contents/MacOS/Godot"
G16 = "ssh:aetherworld@192.168.0.249"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("addr", nargs="?", default=G16)
    parser.add_argument("--key", default=str(Path.home() / ".ssh/aether-world"))
    parser.add_argument("--known-hosts", default=str(Path.home() / ".ssh/aether-world.known_hosts"))
    parser.add_argument("--command", default="aether-world-relay")
    parser.add_argument("--godot", default=os.environ.get("AETHER_GODOT", str(GODOT)))
    parser.add_argument("--view", default="overview",
                        help="overview, follow, monitor, or one of her cameras (cam-1, ...)")
    parser.add_argument("--shot", default="")
    parser.add_argument("--shot-after", default="5")
    args = parser.parse_args()
    if not Path(args.godot).exists():
        print(f"no Godot at {args.godot} (set AETHER_GODOT or --godot)", file=sys.stderr)
        return 2
    gate = Gate(upstream_for(args.addr, args.key, args.known_hosts, args.command)).start()
    argv = [args.godot, "--path", str(ROOT / "godot/spectator"), "--",
            "--port", str(gate.port), "--world", str(ROOT / "godot/world/world.json"), "--view", args.view]
    if args.shot:
        argv += ["--shot", str(Path(args.shot).resolve()), "--shot-after", args.shot_after]
    print(f"watching {args.addr} through 127.0.0.1:{gate.port}")
    try:
        return subprocess.call(argv)
    except KeyboardInterrupt:
        return 0
    finally:
        gate.close()
        if gate.refused:
            print(f"the gate refused {gate.refused} request(s) that were not watching")


if __name__ == "__main__":
    sys.exit(main())
