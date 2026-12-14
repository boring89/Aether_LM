"""The seer's round 2, arm A (12-14): the SigLIP2 zero-shot namer's word list, rule, scorer and recorded result."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


seer_eval = _load("seer_eval", ROOT / "scripts" / "seer_eval.py")
score = _load("seer_siglip_score", ROOT / "scripts" / "seer_siglip_score.py")
convert = _load("convert_siglip", ROOT / "deploy" / "seer" / "convert_siglip.py")
WORDS = json.loads((ROOT / "deploy" / "seer" / "siglip_words.json").read_text())
RESULT = json.loads((ROOT / "tests" / "fixtures" / "seer" / "siglip2_igpu.json").read_text())


def top(*pairs, reject=()):
    return [{"word": w, "text": w or "x", "reject": w in reject or w is None, "prob": p} for w, p in pairs]


class TheWordList(unittest.TestCase):
    def test_names_are_unique_and_rejects_name_nothing(self):
        names = [w["name"] for w in WORDS["words"] if not w.get("reject")]
        self.assertEqual(len(names), len(set(names)))
        self.assertGreaterEqual(len(names), 60)
        self.assertLessEqual(len(names), 100)
        for w in WORDS["words"]:
            if w.get("reject"):
                self.assertIsNone(w["name"])
                self.assertTrue(w["text"])
            else:
                self.assertTrue(seer_eval.norm(w["name"]), w)

    def test_the_rule_was_fixed_at_half(self):
        self.assertEqual(WORDS["rule"]["min_prob"], 0.5)
        self.assertEqual(RESULT["rule"]["min_prob"], 0.5)
        for t in WORDS["templates"]:
            self.assertEqual(t.count("{}"), 1)

    def test_every_word_gets_every_template(self):
        pr = convert.prompts(WORDS)
        self.assertEqual(len(pr), len(WORDS["words"]) * len(WORDS["templates"]))
        self.assertEqual(pr[0], (0, WORDS["templates"][0].format(WORDS["words"][0].get("text") or WORDS["words"][0]["name"])))


class TheRule(unittest.TestCase):
    def test_best_word_over_the_bar_is_the_answer(self):
        self.assertEqual(score.answer(top(("close", 0.6), ("maximize", 0.2)), 0.5), "close")

    def test_under_the_bar_or_a_reject_entry_is_quiet(self):
        self.assertIsNone(score.answer(top(("close", 0.4), ("maximize", 0.2)), 0.5))
        self.assertIsNone(score.answer(top((None, 0.9), ("close", 0.05)), 0.0))
        self.assertIsNone(score.answer([], 0.0))

    def test_margin(self):
        t = top(("close", 0.45), ("maximize", 0.40))
        self.assertEqual(score.answer(t, 0.0, 0.04), "close")
        self.assertIsNone(score.answer(t, 0.0, 0.06))

    def test_leave_one_out_picks_from_the_other_crops(self):
        labels = [{"file": "a.png", "dh": "a", "label": "close", "group": "gui"},
                  {"file": "b.png", "dh": "b", "label": "close", "group": "gui"},
                  {"file": "c.png", "dh": "c", "label": "unnameable", "group": "text"},
                  {"file": "d.png", "dh": "d", "label": "unnameable", "group": "text"}]
        run = {"crops": {"a.png": top(("close", 0.9)), "b.png": top(("close", 0.8)), "c.png": top(("add", 0.3)),
                         "d.png": top(("save", 0.3))}}
        loo = score.leave_one_out(labels, run)
        self.assertEqual(loo["answers"], {"a.png": "close", "b.png": "close"})
        self.assertEqual(loo["all_false"], 0)


class TheRecordedResult(unittest.TestCase):
    def test_the_fixed_rule_rescored_from_the_recorded_answers(self):
        labels = seer_eval.load_labels()
        answers = {c["file"]: c["answer"] for c in RESULT["crops"] if c["answer"]}
        res = seer_eval.score(labels, answers)
        fixed = RESULT["score"]["fixed_rule"]
        self.assertEqual(res["groups"]["gui"]["right"], fixed["gui_right"])
        self.assertEqual(res["all"]["false"], fixed["all_false"])
        self.assertEqual(res["all"]["shown"], fixed["all_shown"])
        self.assertFalse(res["go"])
        self.assertEqual(RESULT["verdict"], "no-go")

    def test_it_ran_on_the_intel_igpu(self):
        self.assertEqual(RESULT["speed"]["device"], "GPU.0")
        self.assertIn("Intel", RESULT["speed"]["device_name"])
        self.assertNotIn("dGPU", RESULT["speed"]["device_name"])
        self.assertTrue(RESULT["conversion"]["ok"])
        self.assertLessEqual(RESULT["speed"]["per_crop"]["p95_s"], 1.0)


if __name__ == "__main__":
    unittest.main()
