"""M31: experiments in the physics lab, as one of Aether's activities."""

from __future__ import annotations

import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.security import Budgets


class Experimenter:
    def __init__(self, plan):
        self.plan, self.asked = plan, []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.asked.append(system)
        if "physics lab" in system:
            return ModelReply(self.plan)
        if system.startswith("You are Aether. You set up this experiment"):
            return ModelReply("LESSON: 摩擦比我想的小，球跑得更遠。\nNEXT: 試試加上空氣阻力。")
        return ModelReply("NONE")


class Clock:
    def __init__(self):
        self.t = 4_000_000.0

    def __call__(self):
        return self.t


class LabDriveTest(unittest.TestCase):
    def make(self, plan):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Experimenter(plan)
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.clock = Clock()
        d = self.drives = self.app.drives
        d.clock, d.rng, d.lab_on = self.clock, random.Random(2), True
        d.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                       awake_since=self.clock.t)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_it_predicts_runs_compares_and_learns(self):
        self.make("EXPERIMENT: throw height=1.5 speed=12 m/s angle=30°\nWHY: 想知道斜拋能飛多遠。\n"
                  "PREDICTION: range 10 m, flight time 1.5 s")
        self.assertFalse(self.drives.should_experiment(0))  # not while someone is with it
        self.assertTrue(self.drives.should_experiment(10 ** 5))
        entry = self.drives.experiment()
        self.assertEqual(entry["kind"], "throw")
        self.assertIn("range", entry["comparison"])
        self.assertAlmostEqual(entry["error"], (abs(10 - 14.93) / 14.93 + abs(1.5 - 1.436) / 1.436) / 2, delta=0.02)
        self.assertEqual(entry["lesson"], "摩擦比我想的小，球跑得更遠。")
        self.assertFalse(self.drives.should_experiment(10 ** 5))  # once in a while
        self.assertIn("did an experiment (throw", self.drives.inner["doings"][-1][1])
        self.assertIn("my prediction was", self.drives.inner["doings"][-1][1])
        self.assertTrue(any(r.text.startswith("我做了一個實驗") for r in self.app.memory.store.recent(20)))
        self.assertEqual(self.drives.inner["to_map"][-1]["kind"], "experiment")  # onto the map in its sleep
        self.clock.t += 11 * 3600
        self.drives.experiment()
        self.assertIn("摩擦比我想的小", self.model.asked[-2])  # the notebook is shown to the next experiment
        self.assertIn("experiment", [r["what"] for r in self.drives.outlook()])

    def test_nonsense_is_not_an_experiment(self):
        self.make("I would rather write a poem.")
        self.assertIsNone(self.drives.experiment())
        self.assertEqual((self.drives.inner.get("lab") or {}).get("count", 0), 0)

    def test_off_with_the_flag(self):
        self.make("EXPERIMENT: bounce")
        self.drives.lab_on = False
        self.assertFalse(self.drives.should_experiment(10 ** 5))
        self.assertNotIn("experiment", [r["what"] for r in self.drives.outlook()])


if __name__ == "__main__":
    unittest.main()


class KindsTriedTest(unittest.TestCase):
    """12-27: she ran a throw 23 times running; the notebook now says which kinds the last ones were."""

    def test_the_notebook_tallies_kinds_and_names_the_untried(self):
        from aether.drives.lab import LabMixin
        found = [{"kind": "throw", "setup": f"throw speed={s}", "lesson": "x"} for s in range(10)] + \
                [{"kind": "collide", "setup": "collide m1=1", "lesson": "y"}]
        said = LabMixin._kinds_tried(found)
        self.assertIn("Your last 11 experiments by kind: throw 10, collide 1", said)
        self.assertIn("not among them: bounce, pendulum, slope, spring.", said)
        self.assertEqual(LabMixin._kinds_tried(found[:2]), "")  # too few to say anything
