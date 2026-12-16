#!/usr/bin/env python3
"""M52: her pictures (what she sees in the mirror, or ahead with --kind eyes), drawn by the spectator where
AETHER_WORLD_RENDER_AT says (mac by default).

    python scripts/world_mirror.py out.png                          # her look in the world on the G16
    python scripts/world_mirror.py out.png --addr tcp:127.0.0.1:7471
    python scripts/world_mirror.py out.png --try hair=twin-tails hair-colour=silver top=hoodie name=Mira

With ``--try``, a world of its own (the Python rules, nothing saved) is given that look through the mirror's
actions, one change at a time as she would make them; no real world is touched.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aether.world import mirror  # noqa: E402
from aether.world.bridge import WorldBridge, connect  # noqa: E402
from aether.world.fake import FakeWorld  # noqa: E402


def tried(changes: list[str]) -> dict:
    w = FakeWorld()
    b = WorldBridge(w.session())
    b.hello("agent")
    b.act("mirror")
    for change in changes:
        part, _, value = change.partition("=")
        if part in ("name", "pronouns"):
            b.act("look_text", part, text=value)
        else:
            b.act("look_set", part, value)
    print(b.act("mirror")["result"]["text"])
    return b.state()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--addr", default="ssh:ych@192.168.0.249")
    parser.add_argument("--command", default="aether-world-relay")
    parser.add_argument("--kind", choices=("mirror", "eyes"), default="mirror")
    parser.add_argument("--try", dest="changes", nargs="*", help="part=option ... in a world of its own")
    args = parser.parse_args()
    if args.changes is not None:
        reply = tried(args.changes)
    else:
        b = WorldBridge(connect(args.addr, command=args.command))
        b.hello("spectator")
        reply = b.state()
        b.close()
    print(mirror.render(args.kind, reply, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
