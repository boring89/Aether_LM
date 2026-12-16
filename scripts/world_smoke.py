#!/usr/bin/env python3
"""M45: one scripted visit to the world, against a real server, and the same visit against the Python
rules, compared step by step. The server must be freshly started on an empty data folder.

    python scripts/world_smoke.py tcp:127.0.0.1:7471   # a server started with --body line (M51)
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
    # M48: breaking, planting, making, water
    ("break", None, None),                  # the apple: seed-100, seed-101
    ("break", None, None),                  # refused: not holding
    ("pick_up", "seed-100", None),
    ("plant", None, None),                  # plant-102
    ("pick_up", "seed-101", None),
    ("plant", None, None),                  # refused: no room
    ("place", "seed-101", "here"),
    ("go_to", "basket", None),
    ("wait", 20),
    ("pick_up", "stick", None),
    ("fill", None, None),                   # refused: no water
    ("go_to", "stone-1", None),
    ("wait", 20),
    ("make", "stick", "bench"),             # refused: no recipe or too far
    ("make", "stick", "stone-1"),           # hammer-103
    ("go_to", "cabin", None),
    ("wait", 30),
    ("pick_up", "cup", None),
    ("break", None, None),                  # refused: not breakable
    ("go_to", "pond", None),
    ("wait", 30),
    ("fill", None, None),
    ("fill", None, None),                   # refused: already full
    ("water", "cup", "bench"),              # refused: not a plant
    ("go_to", "oak", None),
    ("wait", 30),
    ("look_at", "plant-102", None),
    ("water", "cup", "plant-102"),
    ("look_at", "plant-102", None),
    ("look_at", "cup", None),
    # M49: her body. Balance on the bench, practice, throwing.
    ("throw", "cup", "oak-tree"),           # refused: too close
    ("balance", "oak-tree", None),          # refused: not something to stand on
    ("balance", "bench", None),             # refused: not visible or too far
    ("go_to", "bench", None),
    ("wait", 30),
    ("balance", "bench", None),
    ("practise", "bench", None),
    ("practise", "bench", None),
    ("practise", "bench", None),
    ("balance", "bench", None),
    ("throw", "cup", "bench"),              # refused: too close
    ("go_to", "pond", None),
    ("wait", 30),
    ("throw", "cup", "nothing"),            # refused: no such thing
    ("practise", "cup", "bench"),
    ("practise", "cup", "bench"),
    ("throw", "cup", "bench"),
    ("throw", "cup", "bench"),              # refused: hands empty
    ("practise", "cup", "bench"),           # refused: hands empty
    ("go_to", "cup", None),
    ("wait", 30),
    ("pick_up", "cup", None),               # what the hand can tell
    ("look_around", None, None),
    # M50: her cameras and the monitor.
    ("camera_switch", "monitor", None),     # refused: not hers
    ("camera_take", "monitor", None),       # refused: not hers
    ("camera_place", None, None),
    ("camera_switch", "cam-1", None),       # off
    ("camera_switch", "cam-1", None),       # on
    ("camera_switch", "cam-7", None),       # refused: no such camera
    ("go_to", "oak", None),
    ("wait", 30),
    ("camera_take", "cam-1", None),         # refused: too far
    ("camera_place", None, None),
    ("camera_place", None, None),
    ("camera_place", None, None),           # refused: three are out
    ("camera_take", "cam-2", None),
    ("camera_switch", "cam-1", None),       # off, from far away
    ("look_around", None, None),
    # M51: sitting, lying, getting up (the rules' part; a server with --body line moves her).
    ("sit", "bench", None),                 # refused: too far
    ("sit", "oak-tree", None),              # refused: not a seat
    ("lie_down", None, None),
    ("go_to", "pond", None),                # refused: not standing
    ("sit", None, None),                    # refused: not standing
    ("camera_place", None, None),           # refused: not standing
    ("get_up", None, None),
    ("get_up", None, None),                 # refused: already standing
    ("sit", None, None),
    ("look_around", None, None),
    ("get_up", None, None),
    ("go_to", "bench", None),
    ("wait", 30),
    ("sit", "bench", None),
    ("look_around", None, None),
    ("get_up", None, None),
    # M52: the mirror and her look
    ("mirror", None, None),                 # refused: no mirror within reach
    ("look_choose", "hair", None),          # refused: no mirror within reach
    ("look_back", None, None),
    ("go_to", "meadow", None),
    ("wait", 30),
    ("mirror", None, None),
    ("look_choose", "hair", None),
    ("look_set", "hair", "twin-tails"),
    ("look_set", "hair", "twin-tails"),     # refused: already
    ("look_set", "hair", "mohawk"),         # refused: no such option
    ("look_set", "wings", "big"),           # refused: no such part
    ("look_choose", "presentation", None),
    ("look_set", "presentation", "androgynous"),
    ("look_set", "hair-colour", "silver"),
    ("look_set", "top", "hoodie"),
    ("look_set", "top-colour", "navy"),
    ("look_set", "bottom", "skirt"),
    ("look_set", "accessory", "scarf"),
    ("look_set", "eyes", "green"),
    ("look_text", "name", None, "  Mi\u200bra \n [7]"),
    ("look_text", "pronouns", None, "\u2063 ./ \U0001F600"),  # refused: nothing left of it
    ("look_text", "pronouns", None, "they/them"),
    ("look_text", "name", None, "Mira 7"),  # refused: already
    ("look_text", "name", None, "小雨"),
    ("look_text", "nickname", None, "x"),   # refused: no such field
    ("mirror", None, None),
    ("look_choose", "build", None),
    ("look_around", None, None),            # takes her away from the lists
    ("look_set", "build", "sturdy"),
    ("look_back", None, None),
    ("lie_down", None, None),
    ("mirror", None, None),                 # refused: not standing
    ("get_up", None, None),
    ("see", None, None),                    # M52: a picture from her eyes is drawn on her side; here only words
]


def summary(observation: dict, loose: bool = False) -> dict:
    me = observation["self"]
    if loose:
        return {"place": me["place_id"], "doing": me["doing"], "holding": (me["holding"] or {}).get("id")}
    return {"place": me["place_id"], "at": [round(me["at"][0], 1), round(me["at"][1], 1)], "facing": me["facing"],
            "doing": me["doing"], "holding": (me["holding"] or {}).get("id"),
            "near": [(o["id"], o["direction"], o.get("in"), tuple(o.get("holds", ()))) for o in observation["near"]],
            "menu": [a["says"] for a in observation["actions"]],
            "weather": observation["weather"]["kind"], "phase": observation["time"]["phase"],
            "season": (observation["time"]["season"], observation["time"]["season_day"]),
            "skills": me.get("skills"), "cameras": observation.get("cameras")}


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
    steps.append(("state", {k: (v["name"], v["in"], v["held"], v["water"], v["at"] and [round(c, 1) for c in v["at"]],
                                (v["plant"] or {}).get("species"))
                            for k, v in state["state"]["objects"].items()}, state["state"]["made"],
                  state["state"]["skills"], state["state"]["cameras"], state["state"]["look"]))
    if show:
        last = bridge.observe()
        print(f"\n{render.describe(last)}\n\nevents so far: {state['seq']}")
    bridge.close()
    return steps


GROWTH_DAYS = 16.5  # world days before now: planted on day 1 of spring, now the fifth day of autumn


def growth_state(folder: Path) -> None:
    """Write a world state from the past into ``folder``: a half-grown apple tree planted 16.5 world days ago.
    A server started on it has to bring it up to now: grow it, and drop its apples."""
    then = time.time() - GROWTH_DAYS * 7200
    world = FakeWorld(data_dir=folder, clock=lambda: then)
    r = world.rules
    r.body["at"] = [2.0, 2.0]
    r.objects["apple-1"]["at"] = [2.0, 2.3]
    for request in ({"action": "pick_up", "target": "apple-1"}, {"action": "break"},
                    {"action": "pick_up", "target": "seed-100"}, {"action": "plant"}):
        r.act(then, request)
    r.plants()[0]["plant"]["growth"] = 6.0
    r.drain()
    world.save()
    for old in folder.glob("events-*.jsonl"):
        old.unlink()
    print(f"wrote {folder / 'state.json'}: start a server on this folder, then --growth-check")


def growth_check(folder: Path, bridge: WorldBridge) -> int:
    import json
    from aether.world.rules import Rules, load_definition
    saved = json.loads((folder / "state.json").read_text("utf-8"))
    bridge.hello("spectator")
    got = bridge.state()
    now = time.time()
    rules = Rules(load_definition(), now, saved)
    rules.tick(now)
    want = rules.state()

    def view(state):
        out = {}
        for k, v in state["objects"].items():
            p = v["plant"]
            out[k] = (v["name"], v["kind"], v["at"] and [round(c, 2) for c in v["at"]],
                      p and (round(p["growth"], 2), int(p["bore"]), round(p["moist_until"])))
        return out, int(state["made"])

    a, b = view(got["state"]), view(want)
    plant = [v for v in got["state"]["objects"].values() if v["plant"]][0]
    apples = sorted(k for k, v in got["state"]["objects"].items() if v["kind"] == "apple" and k != "apple-2")
    print(f"server: {plant['name']}, growth {plant['plant']['growth']:.3f}, fell: {apples}; "
          f"{got['time']['season']} day {got['time']['season_day']}")
    bridge.close()
    if a != b:
        for k in sorted(set(a[0]) | set(b[0])):
            if a[0].get(k) != b[0].get(k):
                print(f"DIFFERS {k}:\n  server: {a[0].get(k)}\n  rules:  {b[0].get(k)}")
        print(f"made: server {a[1]}, rules {b[1]}")
        return 1
    print("growth: the server and the Python rules agree")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--growth-state", type=Path, help="write a past state into this folder and stop")
    parser.add_argument("--growth-check", type=Path, help="compare a server started on that state with the rules")
    parser.add_argument("addr", nargs="?")
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--command", default="aether-world-relay")
    parser.add_argument("--key", default="")
    parser.add_argument("--known-hosts", default="")
    args = parser.parse_args()
    if args.growth_state:
        args.growth_state.mkdir(parents=True, exist_ok=True)
        growth_state(args.growth_state)
        return 0
    if args.growth_check:
        return growth_check(args.growth_check, WorldBridge(connect(args.addr, args.key, args.known_hosts, args.command)))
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
