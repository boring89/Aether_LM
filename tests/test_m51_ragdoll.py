"""M51: her body as a ragdoll in the engine's physics: sitting, lying, getting up, falling, the replay of a
physical log, the numbers-only rule, and (when Godot is on this machine) the real body walking and sitting."""

from __future__ import annotations

import inspect
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from aether.world import render, rules
from aether.world.bridge import WorldBridge, WorldRefused, connect
from aether.world.replay import Replay, load, load_poses
from aether.world.rules import load_definition

from test_m45_world import agent, world
from test_m48_changing import at, says
from test_m49_body import SUFFERING, act, do

ROOT = Path(__file__).resolve().parents[1]
GODOT = Path(os.environ.get("AETHER_GODOT", str(Path.home() / "aether-world-godot/Godot.app/Contents/MacOS/Godot")))
WORLD = ROOT / "godot" / "world"


class PostureTest(unittest.TestCase):
    def setUp(self):
        self.w, self.clock = world()
        self.b = agent(self.w)

    def test_sitting_lying_and_getting_up_through_the_menu(self):
        o = self.b.observe()
        self.assertIn("sit down here", says(o))
        self.assertIn("lie down here", says(o))
        self.assertNotIn("get up", says(o))
        self.assertEqual(do(self.b, o, "sit down here")["text"], "you sit down on the ground")
        o = self.b.observe()
        self.assertEqual(o["self"]["doing"], "sitting on the ground")
        self.assertIn("You are sitting on the ground.", render.describe(o))
        self.assertEqual(says(o)[1], "get up")  # first after looking around
        self.assertFalse(any(s.startswith("walk to") for s in says(o)))  # sitting, she goes nowhere
        self.assertEqual(do(self.b, o, "get up")["text"], "you get up")
        self.assertEqual(self.b.observe()["self"]["doing"], None)
        do(self.b, self.b.observe(), "lie down here")
        self.assertIn("You are lying on the ground.", render.describe(self.b.observe()))
        kinds = [(e["kind"], e["data"].get("posture")) for e in self.w.events if e["kind"] == "posture"]
        self.assertEqual(kinds, [("posture", "sitting"), ("posture", "standing"), ("posture", "lying")])
        self.assertEqual({e["actor"] for e in self.w.events if e["kind"] == "posture"}, {"aether"})

    def test_the_bench_is_a_seat_and_says_what_it_is(self):
        at(self.w, -8.0, 9.6)
        o = self.b.observe()
        text = do(self.b, o, "sit on a wooden bench")["text"]
        self.assertTrue(text.startswith("you sit down on a wooden bench ("), text)
        self.assertIn("hard", text)  # what it is, as facts
        self.assertIn("You are sitting on a wooden bench.", render.describe(self.b.observe()))
        self.assertEqual(self.w.rules.body["seat"], "bench")

    def test_what_needs_her_standing_is_refused_otherwise(self):
        act(self.b, "lie_down")
        for args in (("go_to", "pond"), ("camera_place",), ("sit",), ("lie_down",)):
            with self.assertRaises(WorldRefused) as raised:
                self.b.act(*args)
            self.assertEqual(raised.exception.code, "NOT_STANDING", args)
        at(self.w, -1.0, 0.6)
        act(self.b, "pick_up", "basket")  # within reach, she may still pick things up
        act(self.b, "get_up")
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("get_up")
        self.assertEqual(raised.exception.code, "ALREADY_THERE")
        for target, code in (("oak-tree", "NOT_A_SEAT"), ("bench", "TOO_FAR"), ("nothing", "NO_TARGET")):
            with self.assertRaises(WorldRefused) as raised:
                self.b.act("sit", target)
            self.assertEqual(raised.exception.code, code, target)

    def test_the_menu_stays_short(self):
        at(self.w, -8.0, 9.6)
        for posture in ("standing", "sitting", "lying"):
            self.w.rules.body["posture"] = posture
            self.assertLessEqual(len(says(self.b.observe())), render.MAX_ACTIONS)


class PhysicalRulesTest(unittest.TestCase):
    """With the body in the physics, the rules do not move her; the server tells them."""

    def setUp(self):
        self.w, self.clock = world()
        self.w.rules.physical = True
        self.b = agent(self.w)

    def test_walking_is_the_physics_to_finish(self):
        act(self.b, "go_to", "oak")
        self.clock.now += 60
        self.w.tick()
        self.assertIsNotNone(self.w.rules.body["walk"])  # the rules did not move her
        self.assertEqual(self.w.rules.body["at"], [0.0, 0.0])
        at(self.w, 5.8, 9.1)
        self.w.rules.arrive(self.clock.now, {"seconds": 9.2, "steps": 21, "help_nms": 140.0})
        self.w.flush()
        e = self.w.events[-1]
        self.assertEqual((e["kind"], e["text"]), ("arrive", "you arrived at the old oak"))
        self.assertEqual(e["data"]["at"], [5.8, 9.1])
        self.assertEqual(e["data"]["steps"], 21)
        self.assertIsNone(self.w.rules.body["walk"])

    def test_a_blocked_walk_stops_with_a_fact(self):
        act(self.b, "go_to", "cabin")
        self.w.rules.halt(self.clock.now, {"short_by": 2.4})
        self.w.flush()
        e = self.w.events[-1]
        self.assertEqual(e["text"], "you could not get any nearer to the cabin; something is in the way")
        self.assertIsNone(self.w.rules.body["walk"])

    def test_a_fall_is_a_fact_and_drops_what_she_held(self):
        at(self.w, -1.0, 0.6)
        act(self.b, "pick_up", "basket")
        act(self.b, "go_to", "oak")
        at(self.w, 1.2, 2.5)
        self.w.rules.fall(self.clock.now, {"peak_impulse": 61.3, "impulse_over_limit": False})
        self.w.flush()
        e = self.w.events[-1]
        self.assertEqual(e["text"], "you lost your balance and fell; you are lying on the ground; "
                                    "a wicker basket fell from your hand")
        self.assertEqual((e["data"]["on_the_way_to"], e["data"]["peak_impulse"]), ("the old oak", 61.3))
        r = self.w.rules
        self.assertEqual((r.body["posture"], r.body["holding"], r.body["walk"]), ("lying", None, None))
        self.assertEqual(r.objects["basket"]["at"], [1.2, 2.5])
        o = self.b.observe()
        self.assertIn("You are lying on the ground.", render.describe(o))
        self.assertEqual(says(o)[1], "get up")
        self.assertIsNone(SUFFERING.search(e["text"]))


class PhysicalReplayTest(unittest.TestCase):
    """A log from a ragdoll world replays: her place comes from the log, not from a straight line."""

    def test_the_replay_follows_what_the_physics_said(self):
        d = load_definition()
        ms = 1_800_000_000_000
        ev = []

        def e(kind, data, actor="world", t=None):
            ev.append({"seq": len(ev) + 1, "t": (t if t is not None else ms) / 1000.0, "kind": kind, "actor": actor,
                       "text": "", "data": data})

        e("start", {"epoch_ms": ms, "version": d["version"], "body": "ragdoll"})
        e("act", {"action": {"action": "go_to", "target": "basket"}, "now_ms": ms + 1000, "body_at": [0.0, 0.0]},
          "record", ms + 1000)
        e("arrive", {"at": [-0.9, 0.5], "now_ms": ms + 3000, "target": "basket"}, "aether", ms + 3000)
        e("act", {"action": {"action": "pick_up", "target": "basket"}, "now_ms": ms + 4000,
                  "body_at": [-0.95, 0.52]}, "record", ms + 4000)
        e("act", {"action": {"action": "go_to", "target": "oak"}, "now_ms": ms + 5000, "body_at": [-0.95, 0.52]},
          "record", ms + 5000)
        e("fall", {"at": [0.4, 2.0], "now_ms": ms + 7000}, "aether", ms + 7000)
        e("act", {"action": {"action": "get_up"}, "now_ms": ms + 9000, "body_at": [0.45, 2.1]}, "record", ms + 9000)
        poses = [((ms + 6000) / 1000.0, [[0.1, 0.9, 1.0, 0, 0, 0, 1]] * 16)]
        r = Replay(d, ev, poses)
        self.assertTrue(r.rules.physical)
        s = r.at((ms + 3500) / 1000.0)["state"]
        self.assertEqual(s["body"]["at"], [-0.9, 0.5])
        self.assertIsNone(s["body"]["walk"])
        f = r.at((ms + 6500) / 1000.0)
        self.assertEqual(len(f["pose"]), 16)
        self.assertEqual(f["state"]["body"]["at"], [0.1, 1.0])  # drawn where the pose has her
        s = r.at((ms + 8000) / 1000.0)["state"]
        self.assertEqual((s["body"]["posture"], s["body"]["holding"]), ("lying", None))
        self.assertEqual(s["objects"]["basket"]["at"], [0.4, 2.0])
        s = r.at((ms + 9500) / 1000.0)["state"]
        self.assertEqual(s["body"]["posture"], "standing")


class NumbersOnlyStillTest(unittest.TestCase):
    """The M49 rule holds for the ragdoll: the per-tick numbers stay inside, nothing is said in suffering
    terms, and a fall feeds nothing."""

    def test_no_suffering_words_in_the_body_code(self):
        for path in (WORLD / "ragdoll.gd", WORLD / "main.gd", WORLD / "world.gd"):
            self.assertIsNone(SUFFERING.search(path.read_text(encoding="utf-8")), path.name)
        self.assertIsNone(SUFFERING.search(inspect.getsource(rules)))

    def test_contacts_and_angles_do_not_leave_the_ragdoll(self):
        source = (WORLD / "ragdoll.gd").read_text(encoding="utf-8")
        self.assertIn("var contacts", source)
        main = (WORLD / "main.gd").read_text(encoding="utf-8") + (WORLD / "server.gd").read_text(encoding="utf-8")
        for name in ("contacts", "angles(", "com_velocity"):
            self.assertNotIn(name, main, name)  # the server sends the pose (for drawing), never these


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(GODOT.exists(), "no Godot on this machine")
class RealRagdollTest(unittest.TestCase):
    """The real body, in Godot's physics, in real time (about 40 s)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m51-"))
        self.port = _free_port()
        self.proc = subprocess.Popen([str(GODOT), "--headless", "--path", str(WORLD), "--", "--port", str(self.port),
                                      "--data", str(self.tmp)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    def tearDown(self):
        self.proc.terminate()
        out, _ = self.proc.communicate(timeout=10)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertNotIn("SCRIPT ERROR", out)

    def _pelvis_height(self, b) -> float:
        return b._call("state")["pose"][0][1]

    def test_she_walks_sits_lies_and_gets_up(self):
        b = WorldBridge(connect(f"tcp:127.0.0.1:{self.port}"))
        b.hello()
        state = b._call("state")
        self.assertEqual((state["body"], len(state["pose"])), ("ragdoll", 16))
        for attempt in range(2):  # a fall now and then is allowed: she gets up and goes on once
            b.act("go_to", "cabin")  # 17 m, ending at the table, which is in the way
            for _ in range(40):
                b.wait(1)
                if b.observe()["self"]["doing"] != "walking to the cabin":
                    break
            if b.observe()["self"]["doing"] != "lying on the ground":
                break
            b.act("get_up")
            time.sleep(5)
        kinds = [e["kind"] for e in load(self.tmp)]
        self.assertIn("arrive", kinds)
        self.assertEqual(b.observe()["self"]["place"], "the cabin")
        ground = self._pelvis_height(b) - 0.95
        for action, low, high in (("sit", -1, 0.6), ("get_up", 0.7, 2), ("lie_down", -1, 0.35), ("get_up", 0.7, 2)):
            b.act(action)
            time.sleep(4.5)
            h = self._pelvis_height(b) - ground
            self.assertTrue(low <= h <= high, f"{action}: pelvis {h:.2f} m above where it stood")
        b.close()
        events = load(self.tmp)
        self.assertTrue(all("body_at" in e["data"] for e in events if e["kind"] == "act"))
        poses = load_poses(self.tmp)
        self.assertGreater(len(poses), 50)
        replay = Replay(load_definition(), events, poses)
        last = replay.at(events[-1]["t"])
        self.assertEqual(last["state"]["body"]["posture"], "standing")
        arrive = [e for e in events if e["kind"] == "arrive"][-1]
        self.assertLess(abs(last["state"]["body"]["at"][0] - arrive["data"]["at"][0]), 1.5)  # lying down moves her


@unittest.skipUnless(GODOT.exists(), "no Godot on this machine")
class GaitTest(unittest.TestCase):
    """The walking numbers in godot/world/gait.json, on flat ground, faster than real time."""

    def run_walk(self, goal, push=0.0, **more) -> list[str]:
        gait = json.loads((WORLD / "gait.json").read_text())
        arg = json.dumps({**gait, "goal": goal, "push": push, **more})
        out = subprocess.run([str(GODOT), "--headless", "--path", str(WORLD), "--fixed-fps", "120", "--script",
                              "res://tools/ragdoll_try.gd", "--", "score", arg], capture_output=True, text=True,
                             timeout=120).stdout
        line = [l for l in out.splitlines() if l.startswith("SCORE")]
        self.assertTrue(line, out[-500:])
        return line[0].split()

    def test_she_stands_through_pushes(self):
        out = subprocess.run([str(GODOT), "--headless", "--path", str(WORLD), "--fixed-fps", "120", "--script",
                              "res://tools/ragdoll_try.gd", "--", "stand0"], capture_output=True, text=True,
                             timeout=120).stdout
        self.assertIn("falls 0", out)  # pushed forward, then sideways, with no help at all

    def test_she_walks_there_in_every_direction(self):
        # she does fall now and then (about one walk in ten): at most one of the six
        falls = 0
        for goal in ([0, -12], [8, -8], [12, 0], [-9, 3], [3, 10], [-5, -15]):
            _, x, z, fell, seconds, _help = self.run_walk(goal)
            if fell == "1":
                falls += 1
                continue
            self.assertLess(((float(x) - goal[0]) ** 2 + (float(z) - goal[1]) ** 2) ** 0.5, 0.6, goal)
        self.assertLessEqual(falls, 1)

    def test_on_ground_made_of_triangles_like_the_land(self):
        for goal in ([0, -12], [-9, 3], [3, 10]):
            _, x, z, fell, *_ = self.run_walk(goal, ground="mesh")
            self.assertEqual(fell, "0", goal)
            self.assertLess(((float(x) - goal[0]) ** 2 + (float(z) - goal[1]) ** 2) ** 0.5, 0.6, goal)

    def test_straight_on_and_after_getting_up(self):
        _, x, z, fell, *_ = self.run_walk([0, -6], then=[5, -3], ground="mesh")
        self.assertEqual(fell, "0")
        self.assertLess(((float(x) - 5) ** 2 + (float(z) + 3) ** 2) ** 0.5, 0.6)
        _, x, z, fell, *_ = self.run_walk([-4, -8], lie=True)
        self.assertEqual(fell, "0")

    def test_a_shove_while_walking(self):
        _, x, z, fell, *_ = self.run_walk([8, -8], push=40, ground="mesh")
        self.assertEqual(fell, "0")


if __name__ == "__main__":
    unittest.main()
