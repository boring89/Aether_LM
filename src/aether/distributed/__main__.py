"""python -m aether.distributed status | replicate | recover <empty data dir> [node ...]

Nodes come from AETHER_NODES (separated by ':') unless given after recover.
"""

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    from aether.config import settings
    from aether.distributed import Replicator, recover
    if not argv:
        print(__doc__)
        return 2
    if argv[0] == "recover" and len(argv) >= 2:
        nodes = [Path(p) for p in argv[2:]] or settings.NODES
        print(json.dumps(recover(nodes, Path(argv[1])), indent=1))
        return 0
    from aether.identity import KeyPair
    from aether.maintenance import StateKeeper
    if not settings.NODES:
        print("no nodes: set AETHER_NODES to directories on other devices, separated by ':'")
        return 1
    keeper = StateKeeper(settings.DATA_DIR)
    replicator = Replicator(settings.DATA_DIR, KeyPair(settings.DATA_DIR / "identity"), settings.NODES,
                            k=settings.NODES_K, snapshot=lambda: keeper.root / keeper.snapshot("replica")["name"])
    result = replicator.status() if argv[0] == "status" else replicator.replicate() if argv[0] == "replicate" else None
    if result is None:
        print(__doc__)
        return 2
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
