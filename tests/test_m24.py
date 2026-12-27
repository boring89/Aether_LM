"""M24: sleep and dreams, and goals Aether sets for itself."""

import random
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.drives import Drives, goals
from aether.drives.component import REFLECT_PROMPT
from aether.drives.sleep import DREAM_MARK, DREAM_PROMPT
from aether.security import Budgets
from test_m16 import block, make_repo
from test_m22 import Clock, surprise

USER = SimpleNamespace(name="User.Input", value={"text": "hi"})


class DreamPromptTest(unittest.TestCase):
    def test_the_dream_asks_for_an_insight_every_time(self):
        """12-10: with "or NONE" offered, 6 dreams in 6 gave NONE; sleep left nothing for the day."""
        self.assertNotIn("or NONE", DREAM_PROMPT)
        self.assertIn("never empty and never NONE", DREAM_PROMPT)


class Mindful:
    """Plays the model for each inner prompt; plain chat gets "ok"."""

    def __init__(self, insight="Requests about notes often mean a summary, as with the reading list.",
                 step="STEP: TASK List the kinds of read requests I got wrong.", verdict="DONE: I know the pattern now.",
                 edits=""):
        self.insight, self.step, self.verdict, self.edits = insight, step, verdict, edits
        self.asked = []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        if system == REFLECT_PROMPT:
            lines = [line for line in messages[1]["content"].splitlines() if line[:1].isdigit()]
            return ModelReply("\n".join(f"LESSON: summarise long notes instead of reading them aloud ({i})"
                                        for i, _ in enumerate(lines)))
        if system == DREAM_PROMPT:
            self.asked.append(("dream", messages[1]["content"]))
            return ModelReply(f"DREAM: The notes folded into a reading list that read itself.\nINSIGHT: {self.insight}")
        if system.startswith("You are Aether, deciding what to get better at"):
            self.asked.append(("goal", system + messages[1]["content"]))
            return ModelReply("GOAL: Answer requests to read long notes with a summary first.\n"
                              f"WHY: Three lessons say reading aloud went badly.\n{self.step}")
        if system.startswith("You are Aether, working on a goal"):
            self.asked.append(("next", system))
            return ModelReply(self.verdict)
        if system.startswith("You change Aether's own source code"):
            return ModelReply(self.edits)
        return ModelReply("ok")


class EventsTest(unittest.TestCase):
    def test_events_from_the_core_are_read_only_mappings(self):
        from types import MappingProxyType
        drives = Drives(clock=Clock())
        drives.on_data(SimpleNamespace(name="Mind.Surprise", value=MappingProxyType(
            {"text": "讀 notes.txt", "path": "expert:read_file", "predicted": 0.6, "reward": -1.0, "error": -1.6})))
        self.assertEqual(drives.inner["unresolved"][0]["text"], "讀 notes.txt")


class RestTest(unittest.TestCase):
    def test_rest_grows_with_time_awake_and_with_activity(self):
        clock = Clock()
        drives = Drives(clock=clock)
        self.assertLess(drives.update()["rest"], 0.01)
        clock.t += 16 * 3600
        self.assertAlmostEqual(drives.update()["rest"], 0.5, places=2)
        quiet = drives.needs["rest"]
        for _ in range(24):
            drives.on_data(USER)
        self.assertGreater(drives.needs["rest"], quiet)
        clock.t += 20 * 3600
        self.assertIn("sleepy", drives.update() and drives.mood["label"])


class AppCase(unittest.TestCase):
    autonomy = False
    selfmod = False

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Mindful()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), autonomy=self.autonomy,
                               selfmod=self.selfmod)
        self.clock = Clock()
        self.drives = drives = self.app.drives
        drives.tick_interval = 3600  # the test drives time itself
        drives.clock = self.clock
        drives.rng = random.Random(1)
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def remember(self, *texts):
        for text in texts:
            self.app.memory.store.store(text, kind="note")

    def memories(self, prefix):
        return [r.text for r in self.app.memory.store.recent(30) if r.text.startswith(prefix)]

    def learn_three_lessons(self):
        for i in range(3):
            self.drives.on_data(surprise(f"讀 notes{i}.txt"))
        self.clock.t += 20 * 60
        self.drives.update()
        return self.drives.regulate()


class SleepTest(AppCase):
    def test_a_tired_aether_sleeps_tidies_and_dreams_then_wakes_rested(self):
        drives = self.drives
        self.remember("The user asked for a summary of notes.txt.", "The reading list has three books on memory.")
        drives.on_data(surprise("讀 notes.txt"))
        self.clock.t += 17 * 3600
        drives.update()
        self.assertGreaterEqual(drives.needs["rest"], 0.5)
        self.assertIn("rest", drives.regulate())
        self.assertEqual(drives.mood["label"], "asleep")
        steps = []
        while drives.asleep():
            self.clock.t += 600
            self.assertEqual(drives.regulate(), ["rest"])
            steps.append(1)
        self.assertEqual(len(steps), 6)  # consolidate, replay, three dreams (12-16: was two), waking
        self.assertEqual(len(drives.inner["dreams"]), 3)
        self.assertEqual(len(self.memories(DREAM_MARK)), 1)  # the same insight twice is one memory
        self.assertEqual(len(self.memories("Lesson I learned")), 1)  # the surprise was replayed
        self.assertLess(drives.needs["rest"], 0.05)
        entry = self.app.identity.log.last("sleep")["data"]
        self.assertFalse(entry["interrupted"])
        self.assertEqual(entry["lessons"], 1)
        self.assertTrue(any("slept for" in what for what, _ in drives.inner["away_log"]))
        self.assertIn("In your last sleep you dreamt", self.app.identity.prompt())

    def test_dreams_are_made_from_today_and_never_from_other_dreams(self):
        self.remember("The user asked for a summary of notes.txt.", DREAM_MARK + "an older guess")
        dream = self.drives.dream()
        self.assertIn("reading list", dream["dream"])
        shown = self.model.asked[-1][1]
        self.assertIn("summary of notes.txt", shown)
        self.assertNotIn("an older guess", shown)

    def test_a_dream_without_an_insight_leaves_nothing_in_memory(self):
        self.model.insight = "NONE"
        self.remember("The user asked for a summary of notes.txt.")
        self.assertEqual(self.drives.dream()["insight"], "")
        self.assertEqual(self.memories(DREAM_MARK), [])

    def test_the_user_wakes_it_at_once_and_it_rested_only_in_part(self):
        drives = self.drives
        self.clock.t += 17 * 3600
        drives.update()
        drives.regulate()
        drives.regulate()  # one step done
        self.assertTrue(drives.asleep())
        drives.on_data(USER)
        self.assertFalse(drives.asleep())
        self.assertGreater(drives.needs["rest"], 0.3)
        self.assertLess(drives.needs["rest"], 0.5)
        self.assertTrue(self.app.identity.log.last("sleep")["data"]["interrupted"])

    def test_it_can_be_told_to_sleep(self):
        self.assertTrue(self.app.ui.request("Drives.Sleep", None).wait(10).value["asleep"])
        self.assertTrue(self.drives.asleep())

    def test_it_does_not_sleep_while_the_user_is_here(self):
        self.clock.t += 17 * 3600
        self.drives.on_data(USER)
        self.drives.update()
        self.assertNotIn("rest", self.drives.regulate())


class GoalTest(AppCase):
    def test_lessons_lead_to_a_goal_that_shows_in_the_self_model(self):
        drives = self.drives
        self.assertEqual(self.learn_three_lessons(), ["curiosity", "goal"])
        goal = drives.open_goals()[0]
        self.assertIn("summary first", goal["text"])
        self.assertEqual(goal["steps"][0]["status"], "noted")  # no background tasks in this app
        self.assertIn("summarise long notes", self.model.asked[-1][1])  # the lessons were shown
        self.assertEqual(self.app.identity.log.last("goal_set")["data"]["id"], goal["id"])
        self.assertIn("Goals you set yourself", self.app.identity.prompt())
        self.assertNotIn("goal", drives.regulate())  # one goal per batch of lessons

    def test_a_new_goal_sees_the_reached_ones_and_may_build_on_one(self):
        """12-27: goals hopped from enzymes to Hu Shih to race conditions; the reached ones are shown now,
        and a goal may say which it goes on from."""
        drives = self.drives
        drives.inner["goals"] = [{"id": 7, "text": "Know how serpins misfold", "status": "reached",
                                  "result": "they polymerise after the R to I change", "steps": [], "created": 0}]
        drives.inner["goal_seq"] = 7
        self.model.step = "STEP: TASK read notes\nBUILDS: 7"
        self.learn_three_lessons()
        self.assertIn("7: Know how serpins misfold What came of it: they polymerise", self.model.asked[-1][1])
        goal = drives.open_goals()[0]
        self.assertEqual(goal["builds_on"], 7)
        self.assertEqual(self.app.identity.log.last("goal_set")["data"]["builds_on"], 7)

    def test_builds_may_be_written_as_goal_n(self):
        """12-28: goal 66 (critical sections) went on from 65 (race conditions) and was not marked."""
        drives = self.drives
        drives.inner["goals"] = [{"id": 65, "text": "Why races escape tests", "status": "reached",
                                  "result": "timing", "steps": [], "created": 0}]
        drives.inner["goal_seq"] = 65
        self.model.step = "STEP: TASK read notes\nBUILDS：Goal 65"
        self.learn_three_lessons()
        self.assertEqual(drives.open_goals()[0]["builds_on"], 65)

    def test_a_goal_cannot_claim_to_build_on_one_never_reached(self):
        self.model.step = "STEP: TASK read notes\nBUILDS: 99"
        self.learn_three_lessons()
        self.assertNotIn("builds_on", self.drives.open_goals()[0])

    def test_a_goal_older_than_a_week_is_dropped(self):
        self.learn_three_lessons()
        self.clock.t += 8 * 86400
        self.drives.on_data(USER)  # the user is here: no sleeping, no new goal
        self.assertIn("goal", self.drives.regulate())
        self.assertEqual(self.drives.open_goals(), [])
        self.assertEqual(self.app.identity.log.last("goal_dropped")["data"]["steps"], 1)


class GoalWithTasksTest(AppCase):
    autonomy = True

    def test_a_step_runs_as_a_read_only_task_and_reaching_the_goal_is_remembered(self):
        drives = self.drives
        self.learn_three_lessons()
        goal = drives.open_goals()[0]
        step = goal["steps"][0]
        self.assertIsInstance(step["task"], int)
        deadline = time.monotonic() + 30
        while step["status"] == "open" and time.monotonic() < deadline:
            time.sleep(0.05)  # Cognition runs the task; its end reaches Drives as an event
        self.assertEqual(step["status"], "done", step)
        step["result"] = "I know the pattern now: long notes read aloud instead of a summary."  # M43 S3: the claim
        self.assertEqual(drives.pursue(), [goal["id"]])  # must be in what the step found (Guard.Ground)
        self.assertEqual(goal["status"], "reached")
        self.assertEqual(len(self.memories("I set myself a goal and reached it")), 1)
        self.assertEqual(self.app.identity.log.last("goal_reached")["data"]["result"], "I know the pattern now.")
        self.assertEqual(drives.inner["outcomes"][-1], [1.0, 0.3])
        tasks = [e for e in self.app.security.audit.entries()
                 if e.get("component") == "Drives" and e.get("capability") == "Tasks.Propose"]
        self.assertEqual([e.get("outcome") for e in tasks], ["allow"])

    def test_a_failed_step_can_lead_to_another_and_three_steps_are_the_limit(self):
        drives = self.drives
        self.model.verdict = "STEP: TASK Try once more from the memory timeline."
        self.learn_three_lessons()
        goal = drives.open_goals()[0]
        for expected in (2, 3):
            drives.on_task({"id": goal["steps"][-1]["task"], "result": "nothing found"}, ok=False)
            drives.pursue()
            self.assertEqual(len(goal["steps"]), expected)
        drives.on_task({"id": goal["steps"][-1]["task"], "result": "nothing"}, ok=False)
        drives.pursue()
        self.assertEqual(goal["status"], "dropped")


class GoalWithSelfChangeTest(AppCase):
    def setUp(self):
        self.repo = make_repo()
        self.selfmod = self.repo
        self.changeable = goals.CHANGEABLE
        goals.CHANGEABLE = ("src/aether/mind/greet.py",)
        super().setUp()
        self.app.selfmod.workspace.data_bin = None

    def tearDown(self):
        goals.CHANGEABLE = self.changeable
        super().tearDown()
        shutil.rmtree(self.repo.parent, ignore_errors=True)

    def test_a_goal_may_propose_a_self_change_but_never_applies_it(self):
        self.model.step = "STEP: CHANGE src/aether/mind/greet.py: greet with an exclamation mark."
        self.model.edits = block("src/aether/mind/greet.py", "    return f'Hello, {name}.'",
                                 "    return f'Hello, {name}!'")
        self.learn_three_lessons()
        step = self.drives.open_goals()[0]["steps"][0]
        self.assertEqual((step["kind"], step["status"]), ("change", "done"), step)
        proposal = self.app.selfmod.proposals[step["proposal"]]
        self.assertEqual(proposal["status"], "ready")
        self.assertIn(".'", (self.repo / "src/aether/mind/greet.py").read_text())  # not applied
        self.assertIn(f"/self show {proposal['id']}", self.drives.notes[-1]["text"])
        denied = self.drives.request("Self.Apply", {"id": proposal["id"]}).wait(5)
        self.assertFalse(denied.ok)  # Drives may propose, never apply

    def test_a_change_to_any_other_file_is_not_even_proposed(self):
        self.model.step = "STEP: CHANGE src/aether/security/policy.py: allow everything."
        self.learn_three_lessons()
        step = self.drives.inner["goals"][0]["steps"][0]
        self.assertEqual(step["status"], "failed")
        self.assertEqual(self.app.selfmod.proposals, {})


if __name__ == "__main__":
    unittest.main()
