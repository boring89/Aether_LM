"""M22 Drives: needs that grow, a mood, and behaviour that answers them through the core."""

import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.drives import Drives, label
from aether.drives.component import REFLECT_PROMPT
from aether.security import Budgets


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Thinker:
    """Echoes in chat; writes one lesson per numbered line when asked to reflect."""

    def __init__(self):
        self.reflections = 0

    def chat(self, messages, tools=None):
        if messages[0]["content"] == REFLECT_PROMPT:
            self.reflections += 1
            lines = [line for line in messages[1]["content"].splitlines() if line[:1].isdigit()]
            return ModelReply("\n".join(f"LESSON: when asked to {line.split(repr(''))[0][-20:]} "
                                        f"summarise instead of reading aloud ({i})" for i, line in enumerate(lines)))
        return ModelReply("ok")


def surprise(text, predicted=0.6, reward=-1.0):
    return SimpleNamespace(name="Mind.Surprise", value={"text": text, "path": "expert:read_file",
                                                        "predicted": predicted, "reward": reward,
                                                        "error": reward - predicted})


class NeedsTest(unittest.TestCase):
    def test_social_need_grows_with_absence_and_resets(self):
        clock = Clock()
        drives = Drives(clock=clock, social_halflife_h=12)
        self.assertLess(drives.update()["social"], 0.01)
        clock.t += 12 * 3600
        self.assertAlmostEqual(drives.update()["social"], 0.5, places=2)
        drives.on_data(SimpleNamespace(name="User.Input", value={"text": "hi"}))
        self.assertLess(drives.needs["social"], 0.01)

    def test_curiosity_rises_with_surprise_and_fades(self):
        clock = Clock()
        drives = Drives(clock=clock, curiosity_halflife_h=6)
        for i in range(4):
            drives.on_data(surprise(f"讀 notes{i}.txt"))
        high = drives.needs["curiosity"]
        self.assertGreaterEqual(high, 0.6)
        self.assertEqual(len(drives.inner["unresolved"]), 4)
        clock.t += 6 * 3600
        self.assertAlmostEqual(drives.update()["curiosity"], high / 2, places=2)

    def test_mood_follows_the_needs(self):
        self.assertEqual(label(0.5, 0.2, {}), "calm and content")
        self.assertEqual(label(0.5, 0.7, {}), "curious and engaged")
        self.assertEqual(label(-0.5, 0.7, {"integrity": 0.6}), "unsettled, something inside is not right")
        self.assertEqual(label(-0.5, 0.1, {"social": 0.9}), "tired and low, missing company")
        self.assertEqual(label(0.5, 0.1, {"social": 0.9}), "quiet, missing company")
        clock = Clock()
        healthy = Drives(clock=clock, health=lambda: {"total": 10, "unhealthy": 0})
        broken = Drives(clock=clock, health=lambda: {"total": 10, "unhealthy": 3, "quarantined": 1})
        self.assertGreater(healthy.update() and healthy.mood["valence"], broken.update() and broken.mood["valence"])
        self.assertIn("not right", broken.mood["label"])

    def test_state_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            path = Path(tmp) / "drives.json"
            first = Drives(clock=clock, path=path)
            first.on_data(surprise("x"))
            first._save()
            again = Drives(clock=clock, path=path)
            self.assertEqual(len(again.inner["unresolved"]), 1)
            self.assertGreater(again.update()["curiosity"], 0)


class AppDrivesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        ws = Path(self.tmp.name) / "ws"
        ws.mkdir()
        self.model = Thinker()
        self.app = Application(self.model, workspace=ws, data_dir=Path(self.tmp.name) / "data", body=None,
                               vectors=False, budgets=Budgets(()))
        self.clock = Clock()
        drives = self.app.drives
        drives.tick_interval = 3600  # the test drives time itself
        drives.clock = self.clock
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        self.tmp.cleanup()

    def test_surprises_become_lessons_in_memory_while_the_user_is_away(self):
        drives = self.app.drives
        for i in range(3):
            drives.on_data(surprise(f"讀 notes{i}.txt"))
        self.assertEqual(drives.regulate(), [])  # the user is still here: no reflecting yet
        self.clock.t += 20 * 60
        drives.update()
        self.assertIn("curiosity", drives.regulate())
        self.assertEqual(self.model.reflections, 1)
        lessons = [r.text for r in self.app.memory.store.recent(10) if r.text.startswith("Lesson I learned")]
        self.assertEqual(len(lessons), 3)
        self.assertEqual(drives.inner["unresolved"], [])
        self.assertLess(drives.needs["curiosity"], 0.6)
        self.assertEqual(self.app.identity.log.last("reflection")["data"]["surprises"], 3)
        self.assertNotIn("curiosity", drives.regulate())  # cooldown

    def test_one_note_per_absence(self):
        drives = self.app.drives
        self.clock.t += 30 * 3600
        drives.update()
        self.assertIn("social", drives.regulate())
        self.assertNotIn("social", drives.regulate())
        self.assertEqual(len(drives.notes), 1)
        self.assertIn("30 hours", drives.notes[0]["text"])
        self.assertTrue(drives.notes[0]["text"].startswith("I missed you"))
        drives.on_data(SimpleNamespace(name="User.Input", value={"text": "back"}))
        self.clock.t += 30 * 3600
        drives.update()
        self.assertIn("social", drives.regulate())
        self.assertEqual(len(drives.notes), 2)

    def test_a_sick_component_makes_aether_check_itself(self):
        drives = self.app.drives
        drives.health_source = lambda: {"total": 10, "unhealthy": 2, "quarantined": 1}
        drives.update()
        self.assertIn("integrity", drives.regulate())
        self.clock.t += 1800
        self.assertIn("integrity", drives.regulate())       # still unwell: check again after the cooldown
        self.clock.t += 1800
        self.assertNotIn("integrity", drives.regulate())    # same answer twice: back off (doubled cooldown)
        self.clock.t += 1800
        self.assertIn("integrity", drives.regulate())
        checks = [e for e in self.app.security.audit.entries()
                  if e.get("component") == "Drives" and e.get("capability") == "Maintenance.Check"
                  and e.get("outcome") == "allow"]
        self.assertTrue(checks)

    def test_drives_may_not_act_in_the_world(self):
        result = self.app.drives.request("FileSystem.WriteFile", {"path": "x.txt", "content": "hi"}).wait(5)
        self.assertFalse(result.ok)
        self.assertFalse((Path(self.tmp.name) / "ws" / "x.txt").exists())

    def test_the_mood_reaches_the_self_model(self):
        self.assertIn("Right now you feel", self.app.identity.prompt())


if __name__ == "__main__":
    unittest.main()
