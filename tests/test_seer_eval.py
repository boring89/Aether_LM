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

    def test_a_digit_read_in_words_is_still_itself(self):
        two = next(i for i in seer_eval.load_labels(SET / "labels.json") if i["dh"] == "3060060614706040")
        result = seer_eval.score([two], {two["dh"]: "number two"})
        self.assertEqual(result["rows"][0]["verdict"], "accepted")


BSPEC = importlib.util.spec_from_file_location("seer_baseline", ROOT / "scripts" / "seer_baseline.py")
seer_baseline = importlib.util.module_from_spec(BSPEC)
BSPEC.loader.exec_module(seer_baseline)


class TheBaseline(unittest.TestCase):
    """The 9B asked as the Namer asks (12-14): tests/fixtures/seer/baseline_9b.json (the Namer's own 128 px crop)
    and baseline_9b_set.json (the set's 64 px crop, the seer's input)."""

    def setUp(self):
        self.labels = seer_eval.load_labels(SET / "labels.json")

    def test_every_picture_asked_once_and_the_name_is_the_namers(self):
        from aether.perception.eyes.namer import clean_answer

        for name, crop in (("baseline_9b.json", "namer"), ("baseline_9b_set.json", "set")):
            rows = json.loads((SET / name).read_text())
            with self.subTest(name):
                self.assertEqual(sorted(r["dh"] for r in rows), sorted(i["dh"] for i in self.labels))
                for r in rows:
                    self.assertEqual(r["crop"], crop)
                    self.assertEqual(r["name"], None if r["error"] else clean_answer(r["raw"]))
                    self.assertLess(r["seconds"], 30.0)

    def test_the_9b_misses_the_go_bar(self):
        result = seer_eval.score(self.labels, seer_eval.answers_by_key(json.loads((SET / "baseline_9b.json")
                                                                                  .read_text())))
        gui = result["groups"]["gui"]
        self.assertEqual((gui["pictures"], gui["right"], gui["false"]), (22, 11, 11))
        self.assertFalse(result["go"])
        verdicts = {r["dh"]: (r["verdict"], r["answer"]) for r in result["rows"]}
        self.assertEqual(verdicts["0001032323030101"], ("false", "gallery"), "maximise, as in the live trial")

    def test_asking_is_one_at_a_time_and_kept_raw(self):
        class Fake:
            def __init__(self):
                self.asked, self.busy = [], False

            def available(self):
                return True

            def describe(self, path, question):
                assert not self.busy, "never two calls at once"
                self.busy = True
                self.asked.append((Path(path).read_bytes(), question))
                self.busy = False
                if len(self.asked) == 2:
                    raise TimeoutError("slow")
                return "The close button." if len(self.asked) == 1 else "a very long answer of many words"

        labels = self.labels[:4]
        crops = {i["dh"]: (SET / i["file"]).read_bytes() for i in labels}
        fake = Fake()
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            rows = seer_baseline.ask(crops, labels, fake, "set", pause=0.0, limit=3)
        self.assertEqual(len(rows), 3, "the limit holds")
        from aether.perception.eyes.namer import QUESTION
        self.assertEqual([q for _, q in fake.asked], [QUESTION] * 3)
        self.assertEqual(fake.asked[0][0], crops[labels[0]["dh"]])
        self.assertEqual((rows[0]["raw"], rows[0]["name"]), ("The close button.", "the close button"))
        self.assertEqual((rows[1]["raw"], rows[1]["name"]), (None, None))
        self.assertIn("TimeoutError", rows[1]["error"])
        self.assertEqual(rows[2]["name"], None)


class TheIgpuRun(unittest.TestCase):
    """The seer on the G16's Arc iGPU, asked as the eyes ask (12-14): tests/fixtures/seer/seer_igpu.json."""

    def setUp(self):
        self.labels = seer_eval.load_labels(SET / "labels.json")
        self.run = json.loads((SET / "seer_igpu.json").read_text())

    def test_every_picture_answered_once_and_the_name_is_the_views(self):
        from aether.perception.eyes.seer import clean_hint

        crops = self.run["crops"]
        self.assertEqual(sorted(c["dh"] for c in crops), sorted(i["dh"] for i in self.labels))
        nine = {r["dh"]: r["name"] for r in json.loads((SET / "baseline_9b.json").read_text())}
        for c in crops:
            with self.subTest(c["file"]):
                self.assertEqual(c["seer_name"], clean_hint(c["seer_raw"]) if c["seer_raw"] else None)
                self.assertEqual(c["nine_b_name"], nine[c["dh"]])
                self.assertLess(c["seconds"], 1.0)
        self.assertEqual(self.run["service"]["device"], "GPU.0")

    def test_the_scores_are_the_scorers_and_it_is_no_go(self):
        answers = [{"dh": c["dh"], "name": c["seer_name"], "score": c["seer_score"]} for c in self.run["crops"]]
        result = seer_eval.score(self.labels, seer_eval.answers_by_key(answers))
        gui = result["groups"]["gui"]
        self.assertEqual((gui["pictures"], gui["shown"], gui["right"], gui["false"]), (22, 21, 6, 15))
        self.assertEqual(self.run["score"]["view"]["groups"]["gui"]["right"], gui["right"])
        self.assertEqual(self.run["score"]["view"]["all"]["false"], result["all"]["false"])
        self.assertFalse(result["go"])
        verdicts = {r["dh"]: r["verdict"] for r in result["rows"]}
        self.assertEqual({c["dh"]: c["verdict"] for c in self.run["crops"]}, verdicts)
        self.assertEqual(verdicts["0001032323030101"], "right", "maximise, which the 9B called gallery")
        bar = self.run["go_bar"]
        self.assertEqual([k for k, v in bar.items() if not v["pass"]],
                         ["gui_correct_ge_60pct", "false_le_15pct_of_shown", "beats_9b"])
        self.assertEqual(self.run["verdict"], "no-go")
        self.assertLessEqual(self.run["latency"]["per_crop"]["p95_s"], 1.0)
        self.assertLessEqual(len(self.run["nine_b"]["calls"]), 10)


if __name__ == "__main__":
    unittest.main()
