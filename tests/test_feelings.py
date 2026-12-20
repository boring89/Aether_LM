"""12-19: feelings with a cause and an object, appraised from events (``drives/feelings.py``)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aether.drives import Drives
from aether.drives.feelings import Feelings


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def names(found):
    return [f["name"] for f in found]


class AppraisalTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.f = Feelings(clock=self.clock)

    def test_a_problem_is_worry_then_anxiety_once_it_keeps_coming_back(self):
        self.assertEqual(self.f.problem("mind/drives.json: bad")["name"], "worried")
        self.clock.t += 600
        self.f.problem("mind/drives.json: bad")
        self.clock.t += 600
        self.assertEqual(self.f.problem("mind/drives.json: bad")["name"], "anxious")  # back a third time

    def test_all_well_turns_worry_into_relief(self):
        for _ in range(4):
            self.f.problem("x")
            self.clock.t += 300
        self.f.all_well()
        now = {f["name"]: f["intensity"] for f in self.f.now()}
        self.assertGreater(now["relieved"], 0.3)
        self.assertLess(now.get("anxious", 0), 0.3)

    def test_failing_again_is_frustration_and_winning_after_it_pride(self):
        self.assertEqual(self.f.outcome("playing lander", False)["name"], "disappointed")
        self.assertEqual(self.f.outcome("playing lander", False)["name"], "frustrated")
        self.assertEqual(self.f.outcome("playing lander", False)["name"], "frustrated")
        self.assertEqual(self.f.outcome("playing lander", True)["name"], "proud")
        self.assertEqual(self.f.outcome("playing catch", True)["name"], "satisfied")  # its own streak

    def test_feelings_fade_each_at_its_own_pace(self):
        self.f.add("disappointed", "a", 0.8)
        self.f.add("proud", "b", 0.8)
        self.clock.t += 3 * 3600
        now = {f["name"]: f["intensity"] for f in self.f.now()}
        self.assertNotIn("disappointed", now)  # half-life 30 min: gone
        self.assertGreater(now["proud"], 0.35)  # half-life 3 h

    def test_feelings_fade_even_when_looked_at_every_few_seconds(self):
        self.f.add("glad", "a visit", 0.6)
        for _ in range(int(2 * 3600 / 5)):  # two hours, looked at every 5 s as the daemon does
            self.clock.t += 5
            self.f.now()
        self.assertAlmostEqual(self.f.now()[0]["intensity"], 0.3, places=2)  # one half-life

    def test_records_of_her_own_are_appraised_and_the_world_is_not(self):
        self.f.record("played", {"game": "reflex", "name": "lander", "good": True, "kept": True, "average": 0.0})
        self.f.record("quizzed", {"title": "x", "right": True})
        self.f.record("looked", {"title": "a heron", "novelty": 0.9})
        self.assertIsNone(self.f.record("world", {"steps": 10, "place": "the old oak"}))
        self.assertIsNone(self.f.record("played", {"game": "chess", "good": None}))
        found = self.f.now()
        self.assertEqual(sorted(names(found)), ["curious", "disappointed", "satisfied"])
        lander = next(f for f in found if f["name"] == "disappointed")
        self.assertEqual(lander["about_zh"], "玩降落遊戲")

    def test_some_feelings_are_read_off_the_needs(self):
        found = self.f.now({"social": 0.9, "rest": 0.2, "energy": 0.8})
        self.assertEqual(sorted(names(found)), ["irritated", "lonely"])

    def test_words_name_what_and_about_what(self):
        self.f.add("anxious", "damage found in mind/drives.json", 0.8, "mind/drives.json 損壞")
        self.f.add("curious", "a heron", 0.2, "一隻鷺")
        self.assertEqual(Feelings.words(self.f.now()),
                         "anxious (strongly) about damage found in mind/drives.json; curious (a little) about a heron")
        self.assertEqual(Feelings.words(self.f.now(), zh=True), "對mind/drives.json 損壞強烈焦慮；對一隻鷺有點好奇")

    def test_a_feeling_is_reported_new_once_when_it_comes_up(self):
        self.f.add("frustrated", "x", 0.3)
        self.assertEqual(self.f.taken(), [])
        self.f.add("frustrated", "x", 0.3)
        self.assertEqual(names(self.f.taken()), ["frustrated"])
        self.f.add("frustrated", "x", 0.1)
        self.assertEqual(self.f.taken(), [])

    def test_kept_between_starts(self):
        self.f.add("proud", "reaching my goal", 0.6)
        again = Feelings(self.f.state(), clock=self.clock)
        self.assertEqual(names(again.now()), ["proud"])


class DrivesFeelingsTest(unittest.TestCase):
    def make(self, **kw):
        self.clock = Clock()
        self.written = []
        drives = Drives(clock=self.clock, record=lambda kind, data: self.written.append((kind, data)), **kw)
        drives.update()
        return drives

    def test_tonight_damage_becomes_anxiety_about_that_file_and_she_can_say_so(self):
        drives = self.make()
        for _ in range(3):
            drives.on_data(SimpleNamespace(name="Maintenance.Problem",
                                           value={"kind": "file", "detail": "mind/drives.json: bad"}))
            self.clock.t += 300
        drives.update()
        top = drives.mood["feelings"][0]
        self.assertEqual((top["name"], top["about"]), ("anxious", "mind/drives.json: bad"))
        self.assertIn("anxious", drives.feeling())
        self.assertIn("焦慮", drives.stance()["feel_zh"])
        felt = [d for k, d in self.written if k == "felt"]
        self.assertIn("anxious", [d["feeling"] for d in felt])  # a line in her history when it came up

    def test_her_records_are_appraised_on_their_way_to_the_life_log(self):
        drives = self.make()
        for _ in range(3):
            drives.record("played", {"game": "reflex", "name": "lander", "good": False})
        drives.update()
        self.assertEqual(drives.mood["feelings"][0]["name"], "frustrated")
        self.assertEqual([k for k, _ in self.written].count("played"), 3)  # still written as before
        self.assertIn("felt", [k for k, _ in self.written])  # the frustration, once

    def test_company_gladdens(self):
        drives = self.make()
        drives.on_data(SimpleNamespace(name="User.Input", value={"text": "hi there, Aether"}))
        drives.update()
        self.assertIn("glad", names(drives.mood["feelings"]))

    def test_the_mood_event_keeps_its_schema(self):
        drives = self.make()
        sent = []
        drives._emit = lambda name, value: sent.append(value)
        for _ in range(4):
            drives.record("played", {"game": "reflex", "name": "lander", "good": False})
        self.clock.t += 60
        drives.update()
        for value in sent:
            self.assertEqual(set(value), {"label", "valence", "arousal"})

    def test_feelings_survive_a_restart(self):
        path = Path(tempfile.mkdtemp()) / "mind" / "drives.json"
        clock = Clock()
        first = Drives(clock=clock, path=path)
        first.feelings.add("proud", "reaching my goal", 0.6)
        first._save()
        again = Drives(clock=clock, path=path)
        self.assertEqual(names(again.feelings.now()), ["proud"])


if __name__ == "__main__":
    unittest.main()
