"""The seer's evaluation set and its scorer (stage 1, 12-14): tests/fixtures/seer and scripts/seer_eval.py."""

from __future__ import annotations

import importlib.util
import json
import struct
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("seer_eval", ROOT / "scripts" / "seer_eval.py")
seer_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seer_eval)

SET = ROOT / "tests" / "fixtures" / "seer"
WINDOW = {"0001010101030101": "minimize", "0001032323030101": "maximize", "0001130705130101": "close"}


class TheSet(unittest.TestCase):
    def setUp(self):
        self.labels = seer_eval.load_labels(SET / "labels.json")

    def test_every_crop_is_there_once_and_labelled(self):
        self.assertGreaterEqual(len(self.labels), 39)
        self.assertEqual(len({i["dh"] for i in self.labels}), len(self.labels), "de-duplicated by dHash")
        on_disk = {p.name for p in SET.glob("*.png")}
        self.assertEqual(on_disk, {i["file"] for i in self.labels}, "no crop without a label, no label without one")
        for item in self.labels:
            with self.subTest(item["file"]):
                self.assertRegex(item["dh"], r"^[0-9a-f]{16}$")
                self.assertEqual(item["file"], f"{item['dh']}.png")
                self.assertNotEqual(item["label"], seer_eval.UNLABELLED, "every picture looked at and named")
                self.assertIn(item["group"], ("gui", "object", "text"))
                self.assertTrue(item["note"])
                self.assertTrue((ROOT / "tests" / "fixtures" / item["source_fixture"]).exists())
                png = (SET / item["file"]).read_bytes()
                self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
                w, h = struct.unpack(">II", png[16:24])
                self.assertEqual(max(w, h), 64, "the vocabulary's recipe: longer side 64")
                self.assertEqual([w, h], item["size"])
                if item["label"] != seer_eval.UNNAMEABLE:
                    self.assertRegex(item["label"], r"^[a-z][a-z ]{0,23}$", "a name as the vocabulary keeps one")
                    self.assertEqual(seer_eval.norm(item["label"]), item["label"])

    def test_the_window_buttons_the_9b_got_wrong_are_in_it(self):
        by_dh = {i["dh"]: i["label"] for i in self.labels}
        for dh, label in WINDOW.items():
            self.assertEqual(by_dh[dh], label)

    def test_gui_icons_are_the_bulk_of_the_named(self):
        groups = Counter(i["group"] for i in self.labels if i["label"] != seer_eval.UNNAMEABLE)
        self.assertGreaterEqual(groups["gui"], 20)


class Scoring(unittest.TestCase):
    LABELS = [
        {"file": "a.png", "dh": "a" * 16, "label": "close", "group": "gui"},
        {"file": "b.png", "dh": "b" * 16, "label": "maximize", "group": "gui"},
        {"file": "c.png", "dh": "c" * 16, "label": "minimize", "group": "gui"},
        {"file": "d.png", "dh": "d" * 16, "label": "search", "group": "gui"},
        {"file": "e.png", "dh": "e" * 16, "label": "unnameable", "group": "text", "accept": ["2", "two"]},
        {"file": "f.png", "dh": "f" * 16, "label": "unnameable", "group": "object"},
    ]

    def test_names_compare_loosely_but_not_wrongly(self):
        n = seer_eval.norm
        self.assertEqual(n("The Close-Button"), "close")
        self.assertEqual(n(" Magnifying_Glass icon."), "magnifying glass")
        self.assertIn(n("Maximise"), seer_eval.right_names(self.LABELS[1]))
        self.assertNotIn(n("minimize"), seer_eval.right_names(self.LABELS[1]))
        self.assertEqual(seer_eval.right_names(self.LABELS[5]), set(), "nothing is right for an unnameable picture")

    def test_the_live_trial(self):
        """12-14: the 9B called the close X "gallery" and maximise "minimize", and minimise "minimize"."""
        answers = seer_eval.answers_by_key([{"dh": "a" * 16, "name": "gallery", "score": 0.9},
                                            {"dh": "b" * 16, "name": "minimize", "score": 0.9},
                                            {"dh": "c" * 16, "name": "Minimize", "score": 0.9}])
        out = seer_eval.score(self.LABELS, answers)
        gui = out["groups"]["gui"]
        self.assertEqual((gui["right"], gui["false"], gui["shown"], gui["nameable"]), (1, 2, 3, 4))
        self.assertAlmostEqual(gui["correct_rate"], 0.25)
        self.assertAlmostEqual(out["all"]["false_rate"], 2 / 3)
        self.assertAlmostEqual(out["all"]["coverage"], 3 / 6)
        self.assertFalse(out["go"])

    def test_quiet_is_not_false_and_unnameable_names_are(self):
        answers = seer_eval.answers_by_key({"a.png": "x", "b" * 16: "full screen", "c" * 16: "hide",
                                            "d" * 16: "find", "e" * 16: "two", "f" * 16: "coin"})
        out = seer_eval.score(self.LABELS, answers)
        verdicts = {r["file"]: r["verdict"] for r in out["rows"]}
        self.assertEqual(verdicts, {"a.png": "right", "b.png": "right", "c.png": "right", "d.png": "right",
                                    "e.png": "accepted", "f.png": "false"})
        self.assertAlmostEqual(out["all"]["false_rate"], 1 / 6)
        self.assertFalse(out["go"], "17% false is over the bar")
        quiet = seer_eval.score(self.LABELS, seer_eval.answers_by_key({"a" * 16: "close", "b" * 16: "maximize",
                                                                        "c" * 16: "minimize"}))
        self.assertEqual(quiet["all"]["false"], 0)
        self.assertAlmostEqual(quiet["groups"]["gui"]["correct_rate"], 0.75)
        self.assertTrue(quiet["go"])

    def test_a_low_score_is_not_shown(self):
        raw = [{"dh": "a" * 16, "name": "close", "score": 0.9}, {"dh": "f" * 16, "name": "coin", "score": 0.2},
               {"dh": "b" * 16, "name": "", "score": 0.9}, {"dh": "c" * 16, "name": None}]
        self.assertEqual(seer_eval.answers_by_key(raw, min_score=0.5), {"a" * 16: "close"})
        self.assertEqual(set(seer_eval.answers_by_key(raw)), {"a" * 16, "f" * 16})

    def test_the_command(self):
        import contextlib
        import io
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "answers.json"
            path.write_text(json.dumps([{"dh": dh, "name": name, "score": 1.0} for dh, name in WINDOW.items()]))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(seer_eval.main(["score", str(path), "--json"]), 0)
            result = json.loads(out.getvalue())
        self.assertEqual(result["groups"]["gui"]["right"], 3)
        self.assertEqual(result["all"]["false"], 0)


if __name__ == "__main__":
    unittest.main()
