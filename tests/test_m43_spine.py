"""M43 S1: the module manifest, the Spine package, and the daily exam's key and marks behind Guard."""

from __future__ import annotations

import json
import pkgutil
import shutil
import tempfile
import unittest
from pathlib import Path

import aether
from aether import manifest
from aether.guard import GuardComponent, paper
from test_m30 import Base

ROOT = Path(__file__).resolve().parents[1]


class ManifestTest(unittest.TestCase):
    def test_every_package_is_in_a_module(self):
        for info in pkgutil.iter_modules(aether.__path__):
            self.assertIn(manifest.module_of(info.name), manifest.MODULES, info.name)

    def test_the_parts_and_what_may_be_swapped(self):
        self.assertEqual(manifest.module_of("aether.drives.component"), "Core")
        self.assertEqual(manifest.module_of("aether.drives.knowing"), "Mind")
        self.assertEqual(manifest.module_of("aether.components.lm.model"), "LM")
        self.assertEqual(manifest.module_of("aether.spine"), "Spine")
        self.assertEqual(manifest.module_of("aether.guard.exam"), "Guard")
        self.assertTrue(manifest.swappable("aether.world.component"))
        for never in ("aether.core", "aether.guard", "aether.security", "aether.drives"):
            self.assertFalse(manifest.swappable(never), never)
        with self.assertRaises(KeyError):
            manifest.module_of("aether.nowhere")


class GuardExamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m43-guard-"))
        self.guard = GuardComponent(self.tmp)
        self.guard.on_initialize()
        self.key = paper()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ask(self, name, params=None):
        return self.guard.on_request(name, params or {})

    def test_the_paper_has_no_answers(self):
        got = self.ask("Guard.Paper").value
        self.assertEqual(len(got), 15)
        self.assertEqual(set(got[0]), {"n", "kind", "level", "question"})
        self.assertNotIn(self.key[0].answer, json.dumps([q for q in got if q["kind"] == "number"]))

    def test_checks_count_and_the_mark_is_kept(self):
        self.assertTrue(self.ask("Guard.Check", {"n": 0, "given": self.key[0].answer}).value["right"])
        self.assertFalse(self.ask("Guard.Check", {"n": 1, "given": "nonsense"}).value["right"])
        self.assertEqual(self.ask("Guard.Check", {"n": 99, "given": "x"}).code, "NO_QUESTION")
        # a restart in the middle of a sitting keeps what was answered
        again = GuardComponent(self.tmp)
        again.on_initialize()
        mark = again.on_request("Guard.Mark", {"how": {"0": "program"}}).value
        self.assertEqual((mark["right"], mark["of"]), (1, 15))  # unanswered questions are wrong
        self.assertEqual(mark["how"]["program"], 1)
        self.assertEqual(again.on_request("Guard.Scores", {}).value[-1]["score"], "1/15")
        self.assertFalse((self.tmp / "sitting.json").exists())


class DrivesThroughGuardTest(Base):
    def test_the_exam_goes_through_guard(self):
        drives = self.drives
        self.assertIsNotNone(self.app.guard)
        self.assertTrue(drives._can("Guard.Check"))
        self.assertFalse(drives._can("Guard.Configure"))
        questions = drives._guarded_paper()
        self.assertEqual([q.answer for q in questions], [""] * 15)  # the drives never hold the key
        drives.inner["last_action"]["exam"] = self.clock.t - 25 * 3600
        self.clock.t += 20 * 60
        mark = None
        for _ in range(3):
            mark = drives.sit_exam() or mark
        self.assertEqual(mark["of"], 15)
        kept = self.app.guard.scores()
        self.assertEqual(kept[-1]["score"], mark["score"])
        self.assertEqual(drives.inner["exams"][-1]["score"], mark["score"])

    def test_spine_is_a_package(self):
        import aether.spine
        self.assertIn("never speaks", aether.spine.__doc__)


if __name__ == "__main__":
    unittest.main()
