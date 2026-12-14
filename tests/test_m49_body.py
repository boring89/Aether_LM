"""M49: her body's physics (throwing, balance), practice without a model, touch as numbers and facts."""

from __future__ import annotations

import inspect
import random
import re
import unittest

from aether.drives import world as drive_world
from aether.world import body as B
from aether.world import render, rules
from aether.world.bridge import WorldBridge, WorldRefused
from aether.world.rules import load_definition

from test_m45_visit import VisitTest
from test_m45_world import Clock, agent, world
from test_m48_changing import at, says

def do(bridge, observation, text):
    """Act by the first line of the menu that holds the text, as the scripted model does."""
    action = [a for a in observation["actions"] if text in a["says"]]
    assert action, f"{text!r} not offered among {says(observation)}"
    return bridge.act(action[0]["action"], action[0].get("target"), action[0].get("where"))["result"]


def act(bridge, *args):
    return bridge.act(*args)["result"]


D = load_definition()
BODY, THROW, BALANCE = D["body"], D["skills"]["throw"], D["skills"]["balance"]
SUFFERING = re.compile(r"\b(pain|painful|hurt|hurts|hurting|ache|agony|suffer\w*|injur\w*|wound\w*|bruis\w*)\b", re.I)


class PhysicsTest(unittest.TestCase):
    def test_its_own_sine_cosine_and_random_numbers(self):
        import math
        for x in (-2.6, -1.0, 0.0, 0.4, 2.6):
            self.assertAlmostEqual(B.sin_(x), math.sin(x), places=4)
            self.assertAlmostEqual(B.cos_(x), math.cos(x), places=4)
        draws = [B.mix(4517, i, 2, 3) for i in range(2000)]
        self.assertTrue(all(-1.0 <= x < 1.0 for x in draws))
        self.assertLess(abs(sum(draws) / len(draws)), 0.05)
        self.assertEqual(B.mix(4517, 5, 2, 3), B.mix(4517, 5, 2, 3))

    def test_a_throw_is_repeatable_and_obeys_the_arm(self):
        p = B.defaults(THROW)
        a = B.throw(BODY, p, 0.4, 45.0, 6.0, 1, 7)
        self.assertEqual(a, B.throw(BODY, p, 0.4, 45.0, 6.0, 1, 7))
        self.assertNotEqual(a["distance"], B.throw(BODY, p, 0.4, 45.0, 6.0, 1, 8)["distance"])  # a little tremor
        self.assertLessEqual(a["release_speed"], BODY["arm"] * BODY["shoulder_speed"] * 1.031)
        hard = dict(p, gain=6.0, wind=-2.6, release=-0.7)
        light, heavy = B.throw(BODY, hard, 0.15, 999, 9, 1, 0), B.throw(BODY, hard, 1.2, 999, 9, 1, 0)
        self.assertGreater(light["distance"], heavy["distance"])  # the same swing sends a heavy thing less far
        self.assertGreater(heavy["grip_peak"], light["grip_peak"])

    def test_a_thing_slips_when_the_grip_cannot_hold_it(self):
        hard = dict(B.defaults(THROW), gain=6.0, wind=-2.6, release=-0.7)
        dry, wet = B.throw(BODY, hard, 0.4, 60.0, 9, 1, 0), B.throw(BODY, hard, 0.4, 20.0, 9, 1, 0)
        self.assertFalse(dry["slipped"])
        self.assertTrue(wet["slipped"])
        self.assertLess(wet["ticks"], dry["ticks"])
        self.assertLessEqual(wet["grip_peak"], 20.0 + 5.0)

    def test_balance_falls_with_weak_ankles_and_holds_with_good_ones(self):
        weak = B.balance(BODY, BALANCE, {"kp": 0.0, "kd": 0.0, "bias": 0.0}, 0.0, 1, 0)
        self.assertTrue(weak["fell"])
        self.assertLess(weak["seconds"], 5.0)
        self.assertGreater(weak["step_impulse"], 0.0)
        good = B.balance(BODY, BALANCE, {"kp": 600.0, "kd": 110.0, "bias": 0.0}, 0.0, 1, 0)
        self.assertFalse(good["fell"])
        self.assertEqual(good["seconds"], BALANCE["seconds"])
        self.assertEqual(good["step_impulse"], 0.0)
        limit = BODY["mass"] * B.G * BALANCE["half_foot"]
        self.assertLess(good["effort"], limit * BALANCE["seconds"] + 1e-9)  # never more than the foot allows

    def test_practice_gets_better_and_never_worse(self):
        p, done, bests = B.defaults(THROW), 0, []
        for _ in range(3):
            r = B.practise(THROW, p, 20, 4517, done, lambda q, k: B.throw(BODY, q, 0.4, 45.0, 6.0, 4517, k))
            self.assertGreaterEqual(r["best"], r["first"])
            p, done = r["params"], done + 20
            bests.append(r["best"])
        self.assertGreater(bests[0], -1.0)        # from 4 m off to under 1 m in the first 20 tries
        self.assertEqual(bests, sorted(bests))
        for name, (lo, hi, _) in THROW["params"].items():
            self.assertTrue(lo <= p[name] <= hi)
        p, done = B.defaults(BALANCE), 0
        first = None
        for _ in range(3):
            r = B.practise(BALANCE, p, 20, 4517, done, lambda q, k: B.balance(BODY, BALANCE, q, 0.0, 4517, k))
            first = r["first"] if first is None else first
            p, done = r["params"], done + 20
        self.assertLess(first, 3.0)
        self.assertGreater(r["best"], 8.0)
        self.assertGreater(r["flags"]["fell"], 0)  # tries that ended early are counted, as a number


class BodyInTheWorldTest(unittest.TestCase):
    def setUp(self):
        self.w, self.clock = world()
        self.w.rules.d = dict(self.w.rules.d, sight_night=60, sight_day=60)
        self.b = agent(self.w)

    def hold(self, oid, x, z):
        at(self.w, x, z)
        self.w.rules.objects[oid].update(at=[x, z], **{"in": None})
        return act(self.b, "pick_up", oid)

    def test_picking_up_tells_what_the_hand_can_tell_as_facts(self):
        text = self.hold("stone-2", 0.0, 0.0)["text"]
        self.assertRegex(text, r"^you pick up a dark round stone: 600 g, smooth, hard, (cold|cool|warm)(, wet)?$")
        feel = [e for e in self.w.events if e["kind"] == "pick_up"][-1]["data"]["feel"]
        self.assertEqual((feel["mass"], feel["texture"], feel["hard"]), (0.6, "smooth", "hard"))
        self.assertIn("temp_c", feel)

    def test_throwing_is_offered_at_marks_in_range_and_moves_the_thing(self):
        self.hold("stone-1", 14.0, 14.0)  # 6 m west of the standing stone
        o = self.b.observe()
        self.assertIn("throw a smooth white stone at a tall standing stone (6 m)", says(o))
        self.assertIn("practise throwing a smooth white stone at a tall standing stone (20 tries)", says(o))
        text = do(self.b, o, "throw a smooth white stone at a tall standing stone")["text"]
        self.assertRegex(text, r"it flew \d+\.\d m and (hit it|landed \d+\.\d m (short|past it))")
        stone = self.w.rules.objects["stone-1"]
        self.assertFalse(stone["held"])
        self.assertIsNone(self.w.rules.body["holding"])
        self.assertGreater(stone["at"][0], 14.0)          # it went east, towards the stone
        self.assertAlmostEqual(stone["at"][1], 14.0, delta=0.6)
        data = [e for e in self.w.events if e["kind"] == "throw"][-1]["data"]
        for key in ("distance", "wanted", "release_speed", "grip_peak", "grip_limit", "landing_impulse", "ticks"):
            self.assertIsInstance(data[key], (int, float))
        self.assertIn(data["slipped"], (True, False))

    def test_practice_improves_the_throw_and_she_keeps_the_thing(self):
        self.hold("stone-1", 14.0, 14.0)
        before = act(self.b, "throw", "stone-1", "standing-stone")["text"]
        self.hold("stone-1", 14.0, 14.0)
        o = self.b.observe()
        text = do(self.b, o, "practise throwing")["text"]
        m = re.search(r"20 times: now (\d+\.\d) m off on average \(before: (\d+\.\d) m\)", text)
        self.assertLess(float(m.group(1)), float(m.group(2)))
        self.assertEqual(self.w.rules.body["holding"], "stone-1")
        o = self.b.observe()
        self.assertEqual(o["self"]["skills"]["throw"]["tries"], 20)
        self.assertIn("Practised so far: throwing, 20 tries", render.describe(o))
        after = act(self.b, "throw", "stone-1", "standing-stone")["text"]
        off = lambda t: 0.0 if "hit it" in t else float(re.search(r"landed (\d+\.\d) m", t).group(1))  # noqa: E731
        self.assertLess(off(after), off(before))
        event = [e for e in self.w.events if e["kind"] == "practise"][-1]["data"]
        self.assertEqual((event["skill"], event["tries"]), ("throw", 20))
        self.assertEqual(set(event["params"]), set(THROW["params"]))

    def test_what_cannot_be_thrown_or_is_out_of_range_is_refused(self):
        self.hold("stone-1", 19.0, 14.0)
        for where, code in (("standing-stone", "OUT_OF_RANGE"), ("oak-tree", "OUT_OF_RANGE"), ("nothing", "NO_TARGET")):
            with self.assertRaises(WorldRefused) as raised:
                self.b.act("throw", "stone-1", where)
            self.assertEqual(raised.exception.code, code)
        self.b.act("place", "stone-1", "here")
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("throw", "stone-1", "standing-stone")
        self.assertEqual(raised.exception.code, "NOT_HOLDING")
        self.w.rules.d = dict(self.w.rules.d, feel=dict(self.w.rules.d["feel"], lantern=[3.0, "smooth", "hard"]))
        self.hold("lantern", 12.0, 14.0)
        self.assertNotIn("throw a brass lantern", " ".join(says(self.b.observe())))
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("throw", "lantern", "standing-stone")
        self.assertEqual(raised.exception.code, "NOT_THROWABLE")

    def test_balance_on_the_bench_and_practice(self):
        at(self.w, -8.0, 10.0)
        o = self.b.observe()
        self.assertIn("stand on a wooden bench and balance", says(o))
        first = do(self.b, o, "stand on a wooden bench")["text"]
        self.assertRegex(first, r"kept your balance for \d+\.\d s(, then stepped down|, the whole try)$")
        for _ in range(3):
            text = do(self.b, self.b.observe(), "practise balancing")["text"]
        m = re.search(r"now (\d+\.\d) s of 10 on average \(before: (\d+\.\d) s\)", text)
        self.assertGreater(float(m.group(1)), 8.0)
        data = [e for e in self.w.events if e["kind"] == "balance"][-1]["data"]
        self.assertIn(data["impulse_over_limit"], (True, False))
        self.assertIsInstance(data["step_impulse"], (int, float))
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("balance", "oak-tree")
        self.assertEqual(raised.exception.code, "NOT_STANDABLE")
        at(self.w, 0.0, 0.0)
        with self.assertRaises(WorldRefused) as raised:
            self.b.act("balance", "bench")
        self.assertEqual(raised.exception.code, "TOO_FAR")

    def test_skills_outlive_a_restart(self):
        import shutil
        import tempfile
        from pathlib import Path
        from aether.world.fake import FakeWorld
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        w = FakeWorld(data_dir=tmp, clock=self.clock, sleep=self.clock.sleep)
        b = agent(w)
        at(w, -8.0, 10.0)
        b.act("practise", "bench")
        kept = dict(w.rules.skills["balance"]["params"])
        b.close()
        w.close()
        w2 = FakeWorld(data_dir=tmp, clock=self.clock, sleep=self.clock.sleep)
        self.assertEqual(w2.rules.skills["balance"]["params"], kept)
        self.assertEqual(w2.rules.skills["balance"]["tries"], 20)

    def test_she_can_set_a_controllers_numbers_herself(self):
        reply = self.b.transport.request({"id": 9, "op": "act", "action": "set", "target": "throw",
                                          "params": {"gain": 99.0, "release": -0.5}})
        self.assertTrue(reply["ok"])
        self.assertEqual(self.w.rules.skills["throw"]["params"]["gain"], 6.0)  # kept inside its range
        self.assertEqual(self.w.rules.skills["throw"]["params"]["release"], -0.5)
        for bad in ({"power": 1.0}, {"gain": "9"}, {"gain": True}, {"gain": float("inf")}, None):
            reply = self.b.transport.request({"id": 9, "op": "act", "action": "set", "target": "throw", "params": bad})
            self.assertFalse(reply["ok"])
        self.assertNotIn("set", [a["action"] for a in self.b.observe()["actions"]])


class NumbersOnlyTest(unittest.TestCase):
    """The user's rule for M49: touch and impacts are numbers and facts, never a feeling, never a reward."""

    def test_nothing_the_world_says_about_the_body_is_in_suffering_terms(self):
        w, clock = world()
        w.rules.d = dict(w.rules.d, sight_night=60, sight_day=60)
        b = agent(w)
        at(w, 12.0, 14.0)
        w.rules.objects["stone-1"].update(at=[12.0, 14.0])
        said = [act(b, "pick_up", "stone-1")["text"], act(b, "practise", "stone-1", "standing-stone")["text"],
                act(b, "throw", "stone-1", "standing-stone")["text"]]
        at(w, -8.0, 10.0)
        w.rules.skills["balance"]["params"].update(kp=0.0, kd=0.0)  # she will step down, hard
        said += [act(b, "balance", "bench")["text"], act(b, "practise", "bench")["text"]]
        said += [e["text"] for e in w.events] + [render.describe(b.observe())]
        fall = [e for e in w.events if e["kind"] == "balance"][-1]
        self.assertTrue(fall["data"]["fell"])
        self.assertIn("then stepped down", fall["text"])
        for text in said:
            self.assertIsNone(SUFFERING.search(text), text)
        for source in (inspect.getsource(B), inspect.getsource(rules)):
            self.assertIsNone(SUFFERING.search(source))

    def test_the_drive_takes_no_verdict_mood_or_reward_from_the_body(self):
        source = inspect.getsource(drive_world)
        for word in ("mood", "reward", "need", "competence.", "step_impulse", "over_limit", "slipped", "fell"):
            self.assertNotIn(word, source.replace("nothing here feeds competence", ""), word)


class PractisingVisitTest(unittest.TestCase):
    """A scripted model practises through the menu; no model is asked anything during the tries."""

    make = VisitTest.make
    tearDown = VisitTest.tearDown

    def test_she_practises_throwing_and_balancing(self):
        self.make(["pick up a smooth white stone", "practise throwing a smooth white stone", "throw a smooth white stone",
                   "walk to a wooden bench", "practise balancing", "stand on a wooden bench"])
        r = self.fake.rules
        r.d = dict(r.d, sight_night=60, sight_day=60)
        r.body["at"] = [13.0, 14.0]
        r.objects["stone-1"]["at"] = [13.0, 14.0]
        r.objects["bench"]["at"] = [11.0, 20.0]
        self.drives.world_steps = 8
        self.drives.rng = random.Random(1)
        calls_before = len(self.model.seen)
        result = self.drives.visit_world()
        self.assertEqual(result["steps"], 7)
        kinds = [e["kind"] for e in self.fake.events if e["kind"] in ("practise", "throw", "balance")]
        self.assertEqual(kinds, ["practise", "throw", "practise", "balance"])
        self.assertEqual(len(self.model.seen) - calls_before, 7)  # one choice per step; 40 tries cost no call
        self.assertIn("you practise throwing a smooth white stone", self.model.note_prompt)
        for shown in self.model.seen:
            menu = [l for l in shown.splitlines() if l.startswith("[")]
            self.assertLessEqual(len(menu), render.MAX_ACTIONS)
            self.assertIsNone(SUFFERING.search(shown))


if __name__ == "__main__":
    unittest.main()
