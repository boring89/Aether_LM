"""M43 S7: her walking practice: the gait is tuned on a copy of her body, the helping hand let go of step by step,
the measure the task's own; run by the Spine in the background, started and waited for at her sleep."""

from __future__ import annotations

import random
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from aether.spine import walk
from aether.spine.component import SpineComponent


def fake_body(params: dict, trial: dict) -> dict:
    """A stand-in body: she arrives when her step is long enough for the help she has, else falls halfway."""
    help_share = params["walk_limit"] / walk.FULL["walk_limit"]
    gx, gz = trial.get("then", trial["goal"])
    if params["step"] >= 0.40 - 0.15 * help_share:
        return {"at": [gx, gz], "fell": False, "seconds": 12.0, "help": 100 * help_share}
    return {"at": [gx / 2, gz / 2], "fell": True, "seconds": 5.0, "help": 50 * help_share}


class MeasureTest(unittest.TestCase):
    def test_the_measure_is_the_task_not_a_penalty(self):
        trial = {"goal": [0, -10]}
        fell, arrived = walk.measure(trial, {"at": [0, -5], "fell": True, "seconds": 4, "help": 0})
        self.assertEqual((fell, arrived), (5.0, False))  # half way: 5 m gained, nothing taken away for the fall
        score, arrived = walk.measure(trial, {"at": [0, -10], "fell": False, "seconds": 12, "help": 0})
        self.assertTrue(arrived)
        self.assertGreater(score, 10)
        self.assertEqual(walk.measure(trial, None), (0.0, False))  # a try that did not run

    def test_help_numbers_scale_the_hand(self):
        self.assertEqual(walk.help_numbers(0.25), {"walk_limit": 100.0, "lift_limit": 100.0, "lead_limit": 150.0})
        self.assertEqual(walk.help_numbers(0.0)["lead_limit"], 0.0)


class PracticeTest(unittest.TestCase):
    def test_she_lets_go_of_the_help_as_her_gait_improves(self):
        ticks = iter(range(10_000))
        practice = walk.Practice({"gait": {"step": 0.30}}, run=fake_body, workers=2, rng=random.Random(3),
                                 clock=lambda: next(ticks) * 1.0)
        done = practice.session(seconds=60)
        self.assertGreater(done["tries"], 0)
        self.assertLess(practice.help, 1.0)  # the step grew long enough to need less help
        self.assertEqual(done["help_from"], 1.0)
        # what the world gets is a level she mastered: the one before, or the last if she mastered it too
        self.assertIn(practice.mastered["help"], (walk.LEVELS[practice.level - 1], walk.LEVELS[practice.level]))
        self.assertGreaterEqual(practice.mastered["help"], practice.help)
        state = practice.state()
        again = walk.Practice(state, run=fake_body, workers=2)  # the state carries over between sleeps
        self.assertEqual((again.level, again.gait), (practice.level, practice.gait))

    def test_gait_numbers_stay_in_their_ranges(self):
        practice = walk.Practice({"gait": {"step": 0.45, "knee": -1.6}}, rng=random.Random(1))
        practice.sigma = 1.0
        for _ in range(20):
            kid = practice._child()
            for k, (lo, hi) in walk.RANGES.items():
                self.assertTrue(lo <= kid[k] <= hi, k)


class PolicyTest(unittest.TestCase):
    def test_her_feedback_is_learned_only_when_it_helps(self):
        seen = []

        def body(params, trial):
            seen.append("policy" in params)
            # a body that walks further the larger the first weight (up to 0.3)
            w = (params.get("policy") or [0.0])[0]
            gx, gz = trial.get("then", trial["goal"])
            reach = min(1.0, 0.5 + w)
            return {"at": [gx * reach, gz * reach], "fell": reach < 1.0, "seconds": 12.0, "help": 0.0}
        practice = walk.Practice({"gait": {"step": 0.3}}, run=body, rng=random.Random(2), workers=1)
        self.assertEqual(practice.policy, [0.0] * walk.POLICY_SIZE)
        practice.session(seconds=3)
        self.assertFalse(seen[0])  # a zero policy is not sent: the body is as before
        self.assertGreater(practice.policy[0], 0.0)
        kid = practice._policy_child()
        self.assertLessEqual(sum(1 for a, b in zip(kid, practice.policy) if a != b), 8)
        self.assertTrue(all(-2.0 <= w <= 2.0 for w in kid))
        practice.learn_policy = False
        before = list(practice.policy)
        practice.session(seconds=1)
        self.assertEqual(practice.policy, before)


class ControllerTest(unittest.TestCase):
    def test_the_world_gets_her_feedback_weights_with_hyphens(self):
        from aether.spine.component import SpineComponent
        none = SpineComponent._controller({"gait": {"hip_late": 0.1}, "help": 0.5, "policy": [0.0] * 70})
        self.assertEqual(none, {"hip-late": 0.1, "help": 0.5})
        policy = [0.0] * 70
        policy[3] = 0.2
        some = SpineComponent._controller({"gait": {"hip_late": 0.1}, "help": 0.5, "policy": policy})
        self.assertEqual(some["w-3"], 0.2)
        self.assertEqual(some["w-0"], 0.0)  # every weight goes, so a weight back at zero is sent
        self.assertEqual(len([k for k in some if k.startswith("w-")]), 70)


class SpinePractiseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.spine = SpineComponent(self.tmp)
        self.spine.on_initialize()
        self.spine.walk_run = fake_body
        walk_state = {"gait": {"step": 0.30}}
        (self.tmp / "walk.json").write_text(__import__("json").dumps(walk_state))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_start_runs_in_the_background_and_status_reports(self):
        started = self.spine.on_request("Spine.Practise", {"skill": "walk", "op": "start", "seconds": 31.0})
        self.assertTrue(started.value["started"])
        again = self.spine.on_request("Spine.Practise", {"skill": "walk", "op": "start"})
        self.assertFalse(again.value["started"])  # one practice at a time
        self.spine.walk_thread.join(60)
        status = self.spine.on_request("Spine.Practise", {"skill": "walk", "op": "status"}).value
        self.assertFalse(status["running"])
        self.assertIn("tries", status["last"])
        self.assertTrue((self.tmp / "walk.json").exists())

    def test_only_walking(self):
        self.assertFalse(self.spine.on_request("Spine.Practise", {"skill": "throw", "op": "start"}).ok)


if __name__ == "__main__":
    unittest.main()


from test_m24 import AppCase  # noqa: E402


class SleepWalkTest(AppCase):
    def test_her_body_practises_walking_while_she_sleeps(self):
        drives = self.drives
        self.assertFalse(drives.walk_practice)  # no real world here: off
        drives.fall_asleep()
        self.assertNotIn("walk", drives.inner["asleep"]["steps"])
        drives.wake()
        (self.tmp / "data" / "spine").mkdir(parents=True, exist_ok=True)
        (self.tmp / "data" / "spine" / "walk.json").write_text('{"gait": {"step": 0.30}}')
        self.app.spine.walk_run = fake_body
        drives.walk_practice, drives.walk_seconds = True, 31.0
        drives.fall_asleep()
        steps = drives.inner["asleep"]["steps"]
        self.assertEqual(steps[1], "walk")
        self.assertEqual(steps[-1], "walk_wait")
        began = time.monotonic()
        while drives.asleep() and time.monotonic() - began < 120:
            state = drives.inner["asleep"]
            drives.sleep_step()
            time.sleep(0.2)
        self.assertGreater(state["walk"]["tries"], 0)
        record = self.app.identity.log.last("sleep")["data"]
        self.assertIn("help", record["walk"])
        self.assertLessEqual(record["walk"]["help"], 1.0)


import test_m45_visit  # noqa: E402


class WorldWalkTest(unittest.TestCase):
    make = test_m45_visit.VisitTest.make
    tearDown = test_m45_visit.VisitTest.tearDown

    def test_her_body_in_the_world_walks_with_what_it_practised(self):
        self.make(["!LEAVE\nWHY: just looking"])
        spine = self.app.spine
        (spine.folder / "walk.json").write_text(__import__("json").dumps(
            {"gait": dict(__import__("json").loads((walk.WORLD / "gait.json").read_text()), step=0.4),
             "level": 3, "tries": 84,
             "mastered": {"gait": dict(__import__("json").loads((walk.WORLD / "gait.json").read_text()), step=0.4),
                          "help": 0.25}}))
        self.drives.visit_world()
        params = self.fake.rules.skills["walk"]["params"]
        self.assertEqual(params["help"], 0.25)  # the help she mastered, not the level she still practises
        self.assertEqual(params["step"], 0.4)
        self.assertEqual(self.drives.inner["walk_pushed"]["help"], 0.25)
        self.drives.visit_world()  # unchanged: not sent again
        self.assertEqual(self.fake.rules.skills["walk"]["params"]["help"], 0.25)

    def test_nothing_is_sent_before_she_has_practised(self):
        self.make(["!LEAVE\nWHY: just looking"])
        self.drives.visit_world()
        self.assertEqual(self.fake.rules.skills["walk"]["params"]["help"], 1.0)
        self.assertNotIn("walk_pushed", self.drives.inner)
