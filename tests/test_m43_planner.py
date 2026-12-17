"""M43 S3: planner 1 in the Spine, and goals reached only when Guard finds the claim in what was read."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from aether.guard.grounding import grounded
from aether.spine import SpineComponent, plan
from test_m24 import AppCase, Mindful


class PlannerTest(unittest.TestCase):
    def test_knowledge_ends_in_a_claim_that_guard_checks(self):
        steps = [s["action"] for s in plan("knowledge", available={"Library.Search", "Library.Read",
                                                                     "Guard.Ground"})["steps"]]
        self.assertEqual(steps, ["search", "read", "claim", "check"])
        self.assertEqual(plan("knowledge")["steps"][-1]["capability"], "Guard.Ground")

    def test_a_reading_goal_is_planned_as_reading(self):
        steps = [s["action"] for s in plan("knowledge", kind="reading")["steps"]]
        self.assertEqual(steps, ["search", "read", "claim", "check"])
        self.assertTrue(plan("knowledge", available={"Memory.Search", "Guard.Ground"}, kind="reading")["stuck"])

    def test_a_habit_of_her_own_needs_a_self_change(self):
        self.assertEqual([s["action"] for s in plan("self")["steps"]], ["recall", "propose"])
        stuck = plan("self", available={"Memory.Search", "Tasks.Propose", "Guard.Ground"})
        self.assertEqual(stuck["steps"], [])
        self.assertIn("proposed", stuck["stuck"])
        self.assertIn("kind", plan("dance")["stuck"])


class SpineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m43-spine-"))
        self.spine = SpineComponent(self.tmp)
        self.spine.on_initialize()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ask(self, name, **params):
        return self.spine.on_request(name, params).value

    def test_steps_reports_a_retry_then_stuck_and_plans_survive_a_restart(self):
        made = self.ask("Spine.Plan", goal="know whale sleep", needs="knowledge",
                        available=["Library.Search", "Library.Read", "Guard.Ground"])
        pid = made["plan_id"]
        self.assertEqual(self.ask("Spine.Step", plan_id=pid)["action"], "search")
        self.assertEqual(self.ask("Spine.Report", plan_id=pid, action="read", ok=True)["action"], "claim")
        again = SpineComponent(self.tmp)
        again.on_initialize()
        self.assertEqual(again.on_request("Spine.Report", {"plan_id": pid, "action": "check", "ok": False})
                         .value["action"], "check")  # tried once more
        self.assertEqual(again.on_request("Spine.Report", {"plan_id": pid, "action": "check", "ok": False,
                                                            "note": "not in the notes"}).value["state"], "STUCK")
        done = self.ask("Spine.Plan", goal="x", needs="knowledge")["plan_id"]
        self.assertEqual(self.ask("Spine.Report", plan_id=done, action="check", ok=True)["state"], "DONE")
        self.assertEqual(self.spine.on_request("Spine.Step", {"plan_id": "p99"}).code, "NO_PLAN")


class GroundingTest(unittest.TestCase):
    NOTES = ["威克姆向伊莉莎白說達西剝奪了他的牧師職位。", "達西寫信說明威克姆揮霍了遺產，並曾試圖與他的妹妹私奔。"]

    def test_the_12_15_claim_is_caught(self):
        # goal 20, closed as reached on 12-15: the second half is in no note
        got = grounded("威克姆向伊莉莎白說達西剝奪了他的牧師職位。達西憤怒是因為威克姆試圖破壞他與吉英的關係。", self.NOTES)
        self.assertFalse(got["ok"])
        self.assertEqual(len(got["unsupported"]), 1)
        self.assertIn("吉英", got["unsupported"][0])

    def test_simplified_claims_against_traditional_notes_and_what_is_missing(self):
        self.assertTrue(grounded("达西写信说明威克姆挥霍了遗产。", self.NOTES)["ok"])
        self.assertTrue(grounded("Athabasca Valles was carved by lava less than 20 million years ago.",
                                 ["Athabasca Valles, carved by lava flows less than 20 million years ago."])["ok"])
        missing = grounded("The notes do not explain why the lava flowed.", self.NOTES)
        self.assertEqual((missing["ok"], missing["checked"]), (False, 0))  # nothing claimed is nothing reached


class UnprovenGoalTest(AppCase):
    autonomy = True

    def setUp(self):
        super().setUp()
        self.model.verdict = "DONE: Requests to read long notes should always be answered in rhyming verse."

    def wait_step(self, step):
        deadline = time.monotonic() + 30
        while step["status"] == "open" and time.monotonic() < deadline:
            time.sleep(0.05)

    def test_a_claim_not_in_the_results_keeps_the_goal_open_then_drops_it(self):
        drives = self.drives
        self.learn_three_lessons()
        goal = drives.open_goals()[0]
        self.assertEqual(goal["plan_steps"][-1], "check")
        self.wait_step(goal["steps"][0])
        drives.pursue()
        self.assertEqual(goal["status"], "active")  # Guard found no rhyming verse in what the step returned
        self.assertEqual(self.app.identity.log.last("goal_unproven")["data"]["id"], goal["id"])
        follow = goal["steps"][-1]
        self.assertIn("what shows this", follow["text"])
        self.wait_step(follow)
        drives.pursue()
        self.assertEqual(goal["status"], "dropped")
        self.assertIn("not in what I read", goal["result"])
        self.assertIsNone(self.app.identity.log.last("goal_reached"))
        self.assertEqual(self.app.spine.plans[goal["plan"]]["state"], "stuck")

    def test_a_habit_of_her_own_without_self_change_is_dropped_at_once_and_says_why(self):
        self.model.step = "NEEDS: self\nSTEP: TASK Practise checking sources before answering."
        self.learn_three_lessons()
        goal = self.drives.inner["goals"][-1]
        self.assertEqual(goal["status"], "dropped")
        self.assertIn("change to my own code", goal["result"])
        self.assertEqual(goal["steps"], [])  # no reading task was started for it


if __name__ == "__main__":
    unittest.main()
