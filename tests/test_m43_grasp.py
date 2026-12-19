"""M43 hands: five fingers a hand, grasp practice thing by thing, and the Spine running it after walking."""

import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.spine import grasp
from aether.spine.component import SpineComponent
from test_m43_walk import fake_body


def fake_hand(params, trial):
    """A hand that holds a thing when it squeezes hard enough for the thing's weight and reaches deep enough."""
    need = {"box": 0.1, "ball": 0.3, "stone": 0.5, "stick": 0.6, "cup": 0.7}[params["thing"]]
    held = params["squeeze"] >= need and params["depth"] >= 0.5
    return {"rise": 0.3 if held else 0.05, "held": held, "slip": 0.02 if held else 0.3}


class MeasureTest(unittest.TestCase):
    def test_holding_counts_and_less_force_a_little_more(self):
        light, held = grasp.measure({"squeeze": 0.2}, {"rise": 0.3, "held": True, "slip": 0.0})
        hard, _ = grasp.measure({"squeeze": 1.0}, {"rise": 0.3, "held": True, "slip": 0.0})
        dropped, held_too = grasp.measure({"squeeze": 0.2}, {"rise": 0.1, "held": False, "slip": 0.4})
        self.assertTrue(held)
        self.assertFalse(held_too)
        self.assertGreater(light, hard)
        self.assertGreater(hard, dropped)
        self.assertEqual(grasp.measure({}, None), (0.0, False))  # no answer from the bench: nothing, no penalty


class PracticeTest(unittest.TestCase):
    def test_she_masters_things_in_order_and_keeps_the_numbers(self):
        practice = grasp.Practice({"numbers": dict(grasp.START, squeeze=0.2, depth=0.6)}, run=fake_hand,
                                  rng=random.Random(4), workers=1)
        done = practice.session(seconds=5)
        self.assertIn("box", practice.mastered)
        self.assertGreater(done["thing"], 0)
        self.assertGreater(len(practice.mastered), 1)  # squeezes harder as the things get heavier
        for thing, numbers in practice.mastered.items():
            self.assertTrue(fake_hand(dict(numbers, thing=thing), {})["held"], thing)
            for k, (lo, hi) in grasp.RANGES.items():
                self.assertTrue(lo <= numbers[k] <= hi, k)
        again = grasp.Practice(json.loads(json.dumps(practice.state())), run=fake_hand)
        self.assertEqual(again.mastered, practice.mastered)

    def test_when_all_are_held_it_stops(self):
        practice = grasp.Practice({"thing": len(grasp.THINGS)}, run=fake_hand)
        self.assertTrue(practice.done)
        self.assertEqual(practice.session(seconds=5)["rounds"], 0)


class SpineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.spine = SpineComponent(self.tmp)
        self.spine.on_initialize()
        self.spine.walk_run, self.spine.grasp_run = fake_body, fake_hand
        (self.tmp / "walk.json").write_text(json.dumps({"gait": {"step": 0.30}}))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_her_hand_practises_after_walking(self):
        self.spine.grasp_share = 0.8
        self.spine.on_request("Spine.Practise", {"skill": "walk", "op": "start", "seconds": 45.0})
        self.spine.walk_thread.join(120)
        status = self.spine.on_request("Spine.Practise", {"skill": "walk", "op": "status"}).value
        self.assertIn("box", status["last"]["grasp"]["mastered"])
        self.assertIn("box", status["grasp"])
        self.assertTrue((self.tmp / "grasp.json").exists())


@unittest.skipUnless(grasp.GODOT.exists(), "no Godot on this machine")
class BenchTest(unittest.TestCase):
    def test_the_real_hand_lifts_the_box_and_drops_nothing_it_never_closed_on(self):
        got = grasp.godot_try(dict(grasp.START, thing="box"), {"at": [0, 0]})
        self.assertTrue(got["held"])
        self.assertGreater(got["rise"], 0.25)
        loose = grasp.godot_try(dict(grasp.START, thing="box", fingers=-1.0, thumb=-1.0, open=-1.0), {"at": [0, 0]})
        self.assertFalse(loose["held"])  # a hand kept wide open lifts nothing: the physics, not a rule

    def test_a_new_hand_does_not_fling_what_lies_at_the_origin(self):
        """12-19: the hand stood a moment at the origin before it was placed, and flung the ball 6 mm off the
        middle off the ground (it ended 78 m below): 540 of her tries were scored on that one broken trial."""
        open_hand = dict(grasp.START, thing="ball", fingers=-1.0, thumb=-1.0, open=-1.0)
        got = grasp.godot_try(open_hand, {"at": [0.006, 0.0]})
        self.assertGreater(got["rise"], -0.01)  # it stays where it lay (flung, it fell off the ground: -78)


if __name__ == "__main__":
    unittest.main()
