"""M50: her cameras, the one monitor, and the world replayed from its event log."""

from __future__ import annotations

import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.world import render
from aether.world.bridge import WorldBridge, WorldRefused
from aether.world.fake import FakeWorld
from aether.world.replay import Replay, frames, load
from aether.world.rules import load_definition

from test_m45_visit import VisitTest
from test_m45_world import Clock, agent, world
from test_m48_changing import at, says
from test_m49_body import act, do


class CamerasTest(unittest.TestCase):
    def setUp(self):
        self.w, self.clock = world()
        self.b = agent(self.w)

    def test_she_knows_of_the_monitor_and_cannot_switch_it(self):
        o = self.b.observe()
        self.assertEqual(o["cameras"], [{"id": "monitor", "name": "the monitor", "on": True, "yours": False}])
        self.assertIn("Cameras: the monitor (not yours; it is always on and you cannot switch it off).",
                      render.describe(o))
        self.assertFalse(any("monitor" in line for line in says(o)))  # nothing on the menu touches it
        for action in ("camera_switch", "camera_take"):
            with self.assertRaises(WorldRefused) as raised:
                self.b.act(action, "monitor")
            self.assertEqual(raised.exception.code, "NOT_ALLOWED")
        self.assertEqual(self.b.observe()["cameras"][0]["on"], True)
        self.assertEqual([e["data"]["error"] for e in self.w.events if e["kind"] == "refused"], ["NOT_ALLOWED"] * 2)

    def test_placing_switching_and_taking_down(self):
        at(self.w, -10.0, 8.0)
        self.w.rules.body["facing"] = "east"
        o = self.b.observe()
        text = do(self.b, o, "set up a camera here, looking east")["text"]
        self.assertEqual(text, "you set up camera 1 at the pond, looking east; it is on")
        cam = self.w.rules.cameras["cam-1"]
        self.assertEqual((cam["at"], cam["yaw"], cam["on"]), ([-10.0, 8.0], 90, True))
        o = self.b.observe()
        self.assertIn("camera 1 at the pond, on", render.describe(o))
        self.assertIn("switch camera 1 (at the pond) off", says(o))
        self.assertIn("take camera 1 down", says(o))
        at(self.w, 6.0, 10.0)  # far away: she can still switch it, but not take it down
        o = self.b.observe()
        self.assertNotIn("take camera 1 down", says(o))
        self.assertEqual(do(self.b, o, "switch camera 1")["text"], "you switch camera 1 off")
        self.assertIn("switch camera 1 (at the pond) on", says(self.b.observe()))
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("camera_take", "cam-1")
        self.assertEqual(raised.exception.code, "TOO_FAR")
        at(self.w, -10.0, 8.5)
        self.assertEqual(act(self.b, "camera_take", "cam-1")["text"], "you take camera 1 down")
        self.assertEqual(self.w.rules.cameras, {})
        changes = [(e["data"]["camera"], e["data"]["change"]) for e in self.w.events if e["kind"] == "camera"]
        self.assertEqual(changes, [("cam-1", "place"), ("cam-1", "off"), ("cam-1", "take")])
        placed = [e for e in self.w.events if e["kind"] == "camera"][0]["data"]  # pose and time are in the log
        self.assertEqual((placed["at"], placed["yaw"], placed["height"]), ([-10.0, 8.0], 90, 1.5))
        self.assertIn("world_seconds", placed)

    def test_no_more_than_three_and_unknown_ones_are_refused(self):
        for _ in range(3):
            self.b.act("camera_place")
        self.assertFalse(any("set up a camera" in line for line in says(self.b.observe())))
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("camera_place")
        self.assertEqual(raised.exception.code, "FULL")
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("camera_switch", "cam-9")
        self.assertEqual(raised.exception.code, "NO_TARGET")
        self.b.act("camera_take", "cam-2")
        self.assertEqual(act(self.b, "camera_place")["text"].split(" at ")[0], "you set up camera 4")
        self.assertLessEqual(len(self.b.observe()["actions"]), render.MAX_ACTIONS)


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clock = Clock()
        self.w = FakeWorld(data_dir=self.tmp, clock=self.clock, sleep=self.clock.sleep)
        self.w.rules.d = dict(self.w.rules.d, sight_night=60, sight_day=60)
        self.b = agent(self.w)

    def live_a_little(self):
        b, c = self.b, self.clock
        b.act("camera_place")
        c.now += 0.5
        b.act("go_to", "basket")
        b.wait(30)
        b.act("pick_up", "basket")
        c.now += 0.7
        b.act("go_to", "stick")
        c.now += 0.4                      # still walking
        self.w.tick()
        self.mid = (c.now, list(self.w.rules.state()["body"]["at"]))
        b.wait(30)
        b.act("place", "basket", "here")
        b.act("camera_switch", "cam-1")   # off
        c.now += 3.0
        b.act("go_to", "bench")
        b.wait(60)
        b.act("practise", "bench")
        b.act("camera_switch", "cam-1")   # on again
        c.now += 1.0
        b.act("balance", "bench")
        b.act("go_to", "pond")
        c.now += 2.0

    def test_the_log_alone_gives_the_same_world(self):
        self.live_a_little()
        self.w.tick()
        want = self.w.rules.state()
        events = load(self.tmp)
        replay = Replay(self.w.definition, events)
        mid = replay.at(self.mid[0])
        self.assertEqual(mid["state"]["body"]["at"], self.mid[1])       # mid-walk, to the last digit
        self.assertEqual(mid["agent"], "aether")
        got = replay.at(self.clock.now)
        self.assertEqual(got["state"], want)
        with self.assertRaises(ValueError):
            replay.at(self.mid[0])  # only forward

    def test_it_survives_a_restart_and_refusals(self):
        self.b.act("camera_place")
        with self.assertRaises(WorldRefused):
            self.b.act("pick_up", "bench")
        self.b.act("go_to", "basket")
        self.clock.now += 1.0
        self.b.close()
        self.w.close()
        self.clock.now += 500.0
        w2 = FakeWorld(data_dir=self.tmp, clock=self.clock, sleep=self.clock.sleep)
        b2 = agent(w2)
        b2.wait(30)
        b2.act("pick_up", "basket")
        self.clock.now += 1.0
        w2.tick()
        replay = Replay(w2.definition, load(self.tmp))
        before = replay.at(self.clock.now - 300.0)
        self.assertIsNone(before["agent"])  # nobody in her body while the server was down
        self.assertEqual(replay.at(self.clock.now)["state"], w2.rules.state())

    def test_recordings_are_when_her_cameras_were_on(self):
        self.live_a_little()
        events = load(self.tmp)
        replay = Replay(self.w.definition, events)
        recs = replay.recordings()
        self.assertEqual([r["camera"] for r in recs], ["cam-1", "cam-1"])
        self.assertTrue(all(r["hers"] for r in recs))
        self.assertLess(recs[0]["end"], recs[1]["start"])            # the gap is when it was off
        self.assertEqual(recs[1]["end"], replay.end)                  # still on at the end of the log
        self.assertEqual(recs[0]["pose"]["at"], [0.0, 0.0])
        with_monitor = replay.recordings(monitor=True)                # only when asked for
        self.assertEqual([r["camera"] for r in with_monitor if not r["hers"]], ["monitor"])
        theirs = [r for r in with_monitor if not r["hers"]][0]
        self.assertEqual((theirs["start"], theirs["end"]), (replay.begin, replay.end))

    def test_frames_follow_her_through_a_recording(self):
        self.live_a_little()
        events = load(self.tmp)
        rec = Replay(self.w.definition, events).recordings()[0]
        shots = list(frames(self.w.definition, events, rec, per_second=2.0))
        self.assertGreater(len(shots), 20)
        self.assertEqual(shots[0]["camera"]["id"], "cam-1")
        places = {tuple(round(c, 1) for c in f["state"]["body"]["at"]) for f in shots}
        self.assertGreater(len(places), 5)                            # she moves from frame to frame
        self.assertTrue(any(f["state"]["body"]["holding"] == "basket" for f in shots))
        self.assertTrue(all(f["t"] <= rec["end"] for f in shots))

    def test_a_log_of_another_world_is_refused(self):
        self.b.act("camera_place")
        events = load(self.tmp)
        other = dict(self.w.definition, version=self.w.definition["version"] + 1)
        with self.assertRaises(ValueError):
            Replay(other, events)
        with self.assertRaises(ValueError):
            Replay(self.w.definition, [e for e in events if e["kind"] != "start"])


class CameraVisitTest(unittest.TestCase):
    make = VisitTest.make
    tearDown = VisitTest.tearDown

    def test_she_sets_up_a_camera_and_switches_it_through_the_menu(self):
        self.make(["set up a camera here", "walk to a wicker basket", "switch camera 1", "switch camera 1"])
        self.drives.world_steps = 6
        self.drives.rng = random.Random(1)
        result = self.drives.visit_world()
        self.assertEqual(result["steps"], 5)
        changes = [e["data"]["change"] for e in self.fake.events if e["kind"] == "camera"]
        self.assertEqual(changes, ["place", "off", "on"])
        self.assertIn("the monitor (not yours; it is always on and you cannot switch it off)", self.model.seen[0])
        for shown in self.model.seen:
            self.assertNotIn("cam-1", shown)  # she reads names, never ids


if __name__ == "__main__":
    unittest.main()
