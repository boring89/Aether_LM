"""The seer's round 2, arm B (12-14): Qwen3-VL-2B on the iGPU asked as M40's Namer asks; its prompts, scorer and result."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from aether.perception.eyes.namer import QUESTION  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


seer_eval = _load("seer_eval", ROOT / "scripts" / "seer_eval.py")
score = _load("seer_qwen3vl_score", ROOT / "scripts" / "seer_qwen3vl_score.py")
run = _load("qwen3vl_run", ROOT / "deploy" / "seer" / "qwen3vl_run.py")
SPEC = json.loads((ROOT / "deploy" / "seer" / "qwen3vl_prompts.json").read_text())
RESULT = json.loads((ROOT / "tests" / "fixtures" / "seer" / "qwen3vl_igpu.json").read_text())


class ThePrompts(unittest.TestCase):
    def test_the_primary_is_the_namers_own_question(self):
        self.assertEqual(SPEC["primary"], "namer")
        self.assertEqual(SPEC["prompts"]["namer"], QUESTION)
        self.assertEqual(RESULT["prompts"], SPEC)

    def test_the_variant_only_adds_a_context_line(self):
        ctx = SPEC["prompts"]["context"]
        self.assertTrue(ctx.endswith(" " + QUESTION))
        self.assertEqual(ctx[: -len(QUESTION) - 1].count("."), 1)

    def test_generation_is_greedy_and_short(self):
        self.assertFalse(SPEC["generation"]["do_sample"])
        self.assertLessEqual(SPEC["generation"]["max_new_tokens"], 16)


class TheScorer(unittest.TestCase):
    def test_answers_are_cleaned_as_the_namer_cleans_them(self):
        rows = {"a.png": {"raw": " puzzle"}, "b.png": {"raw": "Red_button"}, "c.png": {"raw": "Number Two"},
                "d.png": {"raw": "a very long answer of words"}}
        self.assertEqual(score.cleaned(rows), {"a.png": "puzzle", "c.png": "number two"})

    def test_a_cleaned_away_answer_is_quiet_not_false(self):
        labels = [{"file": "x.png", "dh": "x", "label": "unsaved", "group": "gui"}]
        out = score.evaluate(labels, {"answers": {"namer": {"x.png": {"raw": "Red_button"}},
                                                  "context": {"x.png": {"raw": "dot"}}}}, SPEC)
        self.assertEqual(out["crops"][0]["namer"]["verdict"], "quiet")
        self.assertEqual(out["crops"][0]["context"]["verdict"], "false")

    def test_a_prompts_file_that_drifted_from_the_namer_is_refused(self):
        spec = {**SPEC, "prompts": {**SPEC["prompts"], "namer": "Name it."}}
        with self.assertRaises(SystemExit):
            score.evaluate([], {"answers": {}}, spec)


class TheRunnerHelpers(unittest.TestCase):
    def test_drm_memory_reads_kib_and_mib_and_skips_the_rest(self):
        mem = run.drm_memory({"drm-total-system0": "2460496 KiB", "drm-resident-system0": "3 MiB",
                              "drm-engine-render": "123 ns", "drm-total-stolen-local0": "0"})
        self.assertEqual(mem, {"drm-total-system0": 2460496, "drm-resident-system0": 3072, "drm-total-stolen-local0": 0})

    def test_quantiles(self):
        xs = [0.1 * i for i in range(1, 21)]
        self.assertAlmostEqual(run.quantile(xs, 0.5), 1.1)
        self.assertAlmostEqual(run.quantile(xs, 0.95), 1.9)
        self.assertEqual(run.timing([])["n"], 0)


class TheRecordedResult(unittest.TestCase):
    def test_the_recorded_answers_score_as_recorded(self):
        out = score.evaluate(seer_eval.load_labels(), {"answers": RESULT["run_answers"]}, SPEC)
        self.assertEqual(json.loads(json.dumps(out["summary"])), RESULT["score"])
        self.assertEqual(len(RESULT["crops"]), 39)

    def test_it_ran_on_the_intel_igpu_only(self):
        self.assertEqual(RESULT["speed"]["device"], "GPU.0")
        self.assertIn("Intel", RESULT["speed"]["device_name"])
        self.assertNotIn("dGPU", RESULT["speed"]["device_name"])

    def test_the_verdict_follows_the_bar(self):
        bar = RESULT["go_bar"]
        p = RESULT["score"][SPEC["primary"]]
        self.assertEqual(bar["gui_correct_ge_60pct"]["value"], p["gui_correct"])
        self.assertEqual(bar["false_le_15pct_of_shown"]["value"], p["false_rate"])
        self.assertEqual(RESULT["verdict"], "go" if all(v["pass"] for v in bar.values()) else "no-go")
        self.assertEqual(RESULT["verdict"], "no-go")
        self.assertLessEqual(len(RESULT["nine_b"]["calls"]), 10)


if __name__ == "__main__":
    unittest.main()
