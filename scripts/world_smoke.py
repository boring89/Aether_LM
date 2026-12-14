#!/usr/bin/env python3
"""M45: one scripted visit to the world, against a real server, and the same visit against the Python
rules, compared step by step. The server must be freshly started on an empty data folder.

    python scripts/world_smoke.py tcp:127.0.0.1:7471
    python scripts/world_smoke.py ssh:ych@192.168.0.249 --command /home/ych/aether-world/relay.py
    python scripts/world_smoke.py --fake            # the Python world against itself

Exit status 0 when every step matches.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aether.world import render  # noqa: E402
from aether.world.bridge import WorldBridge, WorldRefused, connect  # noqa: E402
from aether.world.fake import FakeWorld, serve  # noqa: E402

# (action, target, where) or ("wait", seconds)
VISIT = [
    ("look_around", None, None),
    ("pick_up", "apple-1", None),           # refused: too far
    ("look_at", "basket", None),
    ("go_to", "basket", None),
    ("go_to", "pond", None),                # refused: walking
    ("wait", 20),
    ("pick_up", "basket", None),
    ("pick_up", "stick", None),             # refused: hands full
    ("go_to", "stick", None),
    ("wait", 20),
    ("place", "basket", "here"),
    ("pick_up", "stick", None),
    ("place", "stick", "basket"),
    ("look_at", "basket", None),
    ("go_to", "oak", None),
    ("loose",),                             # where a walk is stopped depends on timing: compare less from here
    ("wait", 2),
    ("stop", None, None),
    ("place", None, "here"),                # refused: not holding
    ("pick_up", "oak-tree", None),          # refused: not portable
    ("go_to", "nowhere", None),             # refused: no target
    ("look_around", None, None),
    ("go_to", "oak", None),
    ("wait", 20),
    ("exact",),                             # arrived: the same place again
    ("look_at", "oak-tree", None),
    ("go_to", "apple-2", None),
    ("wait", 20),
    ("pick_up", "apple-2", None),
]


def summary(observation: dict, loose: bool = False) -> dict:
    me = observation["self"]
    if loose:
        return {"place": me["place_id"], "doing": me["doing"], "holding": (me["holding"] or {}).get("id")}
    return {"place": me["place_id"], "at": [round(me["at"][0], 1), round(me["at"][1], 1)], "facing": me["facing"],
            "doing": me["doing"], "holding": (me["holding"] or {}).get("id"),
            "near": [(o["id"], o["direction"], o.get("in"), tuple(o.get("holds", ()))) for o in observation["near"]],
            "menu": [a["says"] for a in observation["actions"]],
            "weather": observation["weather"]["kind"], "phase": observation["time"]["phase"]}


def visit(bridge: WorldBridge, show: bool = False) -> list:
    steps = []
    info = bridge.hello()
    first = bridge.observe()
    steps.append(("hello", info["world"], info["protocol"], summary(first)))
    if show:
        print(f"-- {info['server']} {info.get('engine', '')}\n{render.describe(first)}\n{render.menu(first)}\n")
    loose = False
    for step in VISIT:
        t0 = time.time()
        if step[0] in ("loose", "exact"):
            loose = step[0] == "loose"
            continue
        if step[0] == "wait":
            got = bridge.wait(step[1])
            entry = ("wait", summary(got["observation"], loose))
            line = f"wait {step[1]} s -> {got['waited']} s, at {got['observation']['self']['place']}"
        else:
            try:
                got = bridge.act(*step)
                result = dict(got["result"])
                result.pop("seconds", None)
                if loose and not result.get("done"):
                    result.pop("text")  # "about N s"
                detail = result.pop("detail", None)
                if detail:
                    result["detail"] = (detail["desc"], tuple(detail.get("holds", ())))
                entry = (step, result, summary(got["observation"], loose))
                line = f"{step[0]} {step[1] or ''} {step[2] or ''} -> {got['result']['text']}"
            except WorldRefused as exc:
                entry = (step, exc.code, exc.message)
                line = f"{step[0]} {step[1] or ''} {step[2] or ''} -> refused {exc.code}: {exc.message}"
        steps.append(entry)
        if show:
            print(f"{line}   [{(time.time() - t0) * 1000:.0f} ms]")
    state = bridge.state()
    steps.append(("state", {k: (v["in"], v["held"], v["at"] and [round(c, 1) for c in v["at"]])
                            for k, v in state["state"]["objects"].items()}))
    if show:
        last = bridge.observe()
        print(f"\n{render.describe(last)}\n\nevents so far: {state['seq']}")
    bridge.close()
    return steps


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("addr", nargs="?")
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--command", default="aether-world-relay")
    parser.add_argument("--key", default="")
    parser.add_argument("--known-hosts", default="")
    args = parser.parse_args()
    if not args.fake and not args.addr:
        parser.error("give an address or --fake")

    def reference():
        server, port = serve(FakeWorld())
        return server, WorldBridge(connect(f"tcp:127.0.0.1:{port}"))

    if args.fake:
        server_a, real = reference()
    else:
        real = WorldBridge(connect(args.addr, args.key, args.known_hosts, args.command))
    # the two visits run side by side in time, so walks are as far along in both
    import threading
    server_b, ref = reference()
    box = {}
    thread = threading.Thread(target=lambda: box.update(ref=visit(ref)))
    thread.start()
    got = visit(real, show=True)
    thread.join()
    want = box["ref"]
    bad = 0
    for i, (a, b) in enumerate(zip(got, want)):
        if a != b:
            bad += 1
            print(f"\nDIFFERS at step {i}:\n  server: {a}\n  rules:  {b}")
    print(f"\n{len(got)} steps, {bad} differ from the Python rules")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
