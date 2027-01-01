"""M45: the World capabilities and a visit by the drives (AETHER_WORLD), with the world faked."""

from __future__ import annotations

import random
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.security import Budgets
from aether.world.bridge import WorldAway
from aether.world.fake import FakeWorld


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Visitor:
    """A model that picks by what the menu says: the first line that holds one of its wishes, in order."""

    def __init__(self, wishes):
        self.wishes = list(wishes)
        self.seen = []
        self.notes = 0

    def chat(self, messages, tools=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system.startswith("You are Aether. You just came back"):
            self.notes += 1
            self.note_prompt = system
            return ModelReply("我走到橡樹下，撿起一顆紅蘋果放進籃子裡，早上天色還陰著。")
        if not system.startswith("You are Aether. You are in a small 3D world"):
            return ModelReply("NONE")
        self.seen.append(user)
        if not self.wishes:
            return ModelReply("LEAVE\nWHY: enough for today")
        wish = self.wishes.pop(0)
        if wish.startswith("!"):
            return ModelReply(wish[1:])
        for line in user.splitlines():
            m = re.match(r"\[(\d+)\] (.*)", line)
            if m and wish in m.group(2):
                return ModelReply(f"DO {m.group(1)}\nWHY: {wish}")
        return ModelReply("DO 99")


class VisitTest(unittest.TestCase):
    def make(self, wishes=(), world=True, connect=None):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.clock = Clock()
        self.fake = FakeWorld(clock=self.clock, sleep=self.clock.sleep)
        self.model = Visitor(wishes)
        if world:
            world = connect or self.fake.session
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, world=world)
        self.drives = self.app.drives
        self.drives.rng = random.Random(1)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ask(self, name, params=None):
        return self.drives.request(name, params or {}).wait(20)

    def test_off_by_default(self):
        from aether import world
        self.make(world=None)
        self.assertFalse(world.WORLD)
        self.assertIsNone(self.app.world)
        self.assertFalse(self.drives.should_visit_world(10 ** 6))
        self.assertFalse(self.ask("World.Enter").ok)

    def test_the_capabilities(self):
        self.make()
        self.assertEqual(self.ask("World.Observe").code, "NOT_IN_WORLD")
        self.assertEqual(self.ask("World.Status").value["inside"], False)
        entered = self.ask("World.Enter").value
        self.assertEqual((entered["world"], entered["observation"]["self"]["place_id"]), ("the meadow", "meadow"))
        self.assertTrue(self.ask("World.Status").value["inside"])
        far = self.ask("World.Act", {"action": "pick_up", "target": "apple-1"})
        self.assertTrue(far.ok)  # the world's no is an answer she can read
        self.assertEqual(far.value["refused"], "TOO_FAR")
        self.assertIn("observation", far.value)
        self.assertFalse(self.ask("World.Act", {"action": "fly"}).ok)
        self.assertFalse(self.ask("World.Act", {"action": "go_to", "target": "../etc"}).ok)
        self.assertFalse(self.ask("World.Wait", {"seconds": 3600}).ok)
        walk = self.ask("World.Act", {"action": "go_to", "target": "basket"}).value
        self.assertFalse(walk["result"]["done"])
        waited = self.ask("World.Wait", {"seconds": 30}).value
        self.assertIsNone(waited["observation"]["self"]["doing"])
        self.assertTrue(self.ask("World.Act", {"action": "pick_up", "target": "basket"}).value["result"]["done"])
        self.assertTrue(self.ask("World.Act", {"action": "place", "target": "basket", "where": "here"}).ok)
        self.assertTrue(self.ask("World.Leave").ok)
        self.assertIsNone(self.fake.agent)
        self.assertEqual(self.ask("World.Act", {"action": "look_around"}).code, "NOT_IN_WORLD")
        self.assertEqual(self.ask("World.Status").value["visits"], 1)

    def test_a_visit(self):
        self.make(["walk to a red apple", "pick up a red apple", "walk to a wicker basket",
                   "put a red apple in a wicker basket", "look closely at a wicker basket"])
        d = self.drives
        self.assertTrue(d.should_visit_world(10 ** 5))
        self.assertFalse(d.should_visit_world(1))  # not while the user is here
        t0 = self.clock.now
        result = d.visit_world()
        self.assertEqual((result["steps"], result["left"], result["cut"]), (6, True, False))
        self.assertEqual(self.fake.rules.objects["apple-1"]["in"], "basket")
        self.assertIsNone(self.fake.agent)  # she left; the world goes on
        self.assertGreater(self.clock.now - t0, 10)  # the walking took the world's time
        # what the model was shown: text and a numbered menu, no ids, no coordinates
        first = self.model.seen[0]
        self.assertIn("You are at the meadow", first)
        self.assertIn("What you can do now:\n[1] look around", first)
        self.assertIn("Turns left: 10.", first)
        self.assertNotIn("apple-1", first)
        self.assertIn("You are holding a red apple.", self.model.seen[2])
        self.assertIn("1. you walk towards a red apple", self.model.note_prompt)
        self.assertIn("now at the old oak (walk to a red apple)", self.model.note_prompt)
        self.assertIn("6. you decided to leave (enough for today)", self.model.note_prompt)
        # kept: the dashboard's state, a memory of something she did, the life log
        state = d.inner["world"]
        self.assertIsNone(state["now"])
        self.assertEqual((state["visits"], state["last"]["steps"]), (1, 6))
        self.assertIn("蘋果", state["last"]["note"])
        found = self.ask("Memory.Search", {"query": "小世界 蘋果"})
        self.assertTrue(found.ok)
        self.assertIn("visited the world", d.inner["doings"][-1][1])
        self.assertFalse(d.should_visit_world(10 ** 5))  # not again at once
        # the world's log has all of it
        self.assertEqual([e["kind"] for e in self.fake.events if e["actor"] == "aether"],
                         ["enter", "move", "arrive", "pick_up", "move", "arrive", "place", "look_at", "leave"])

    def test_a_refusal_and_a_muddled_answer_are_shown_back(self):
        self.make(["!DO 99", "!go to the pond please", "walk to the pond"])
        # 99 is not on the list, then prose: two unclear answers in a row end the visit before anything is done
        self.assertIsNone(self.drives.visit_world())
        self.assertIn("not understood", self.model.seen[1])
        self.assertEqual(self.model.notes, 0)
        self.assertIsNone(self.fake.agent)
        self.assertEqual(self.drives.inner["world"]["failed"], 1)
        self.assertEqual(self.drives.inner["world"]["visits"], 0)
        self.assertIn("not understood", self.drives.inner["world"]["why"])  # 01-02: why is kept

    def test_the_steps_are_bounded(self):
        self.make(["look around"] * 50)
        self.drives.world_steps = 4
        result = self.drives.visit_world()
        self.assertEqual((result["steps"], result["left"]), (4, False))
        self.assertEqual(len(self.model.seen), 4)
        self.assertIn("Turns left: 1.", self.model.seen[-1])

    def test_the_world_is_away(self):
        def nobody():
            raise WorldAway("no world at 127.0.0.1:7471")

        self.make(["look around"], connect=nobody)
        d = self.drives
        self.assertEqual(self.ask("World.Enter").code, "WORLD_AWAY")
        self.assertIn("no world", self.ask("World.Status").value["last_error"])
        with self.assertLogs("aether", "WARNING") as logged:
            self.assertIsNone(d.visit_world())
        self.assertIn("could not enter: no world", d.inner["world"]["why"])
        self.assertIn("could not enter: no world", "\n".join(logged.output))
        self.assertEqual(self.model.seen, [])  # no model call for a world that is not there
        # it comes back after world_retry_after, not at once and not after the full gap
        self.assertFalse(d.should_visit_world(10 ** 5))
        d.clock = lambda: __import__("time").time() + d.world_retry_after + 1
        self.assertTrue(d.should_visit_world(10 ** 5))

    def test_the_world_drops_mid_visit(self):
        self.make(["look closely at a wicker basket", "walk to the pond", "look around"])
        session = {}

        def connect():
            session["s"] = self.fake.session()
            real = session["s"].request

            def request(message, timeout=None):
                if message.get("op") == "wait":
                    raise WorldAway("the connection to the world ended")
                return real(message, timeout)

            session["s"].request = request
            return session["s"]

        self.app.world.connect = connect
        result = self.drives.visit_world()
        self.assertEqual((result["steps"], result["cut"]), (1, True))  # what she did before the drop is kept
        self.assertFalse(self.ask("World.Status").value["inside"])


if __name__ == "__main__":
    unittest.main()
