"""M57: her own laws of how things move, written as programs and checked against what her lab measured."""

from __future__ import annotations

import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.core import AbstractComponent, Result, Schema
from aether.drives import growth
from aether.drives.laws import LAW_PROMPT, error_of
from aether.lab import world
from aether.security import Budgets, Risk
from test_m22 import Clock

# a bounce law with the physics right: each bounce reaches e² of the height before
GOOD_BOUNCE = """```python
def predict(x):
    h, e = x["height"], x["e"]
    return {"first_bounce": h * e ** 2, "second_bounce": h * e ** 4}
```
IDEA: 每次反彈的高度是前一次的 e 平方倍。"""
# half right: the first bounce only
ROUGH_BOUNCE = """```python
def predict(x):
    return {"first_bounce": x["height"] * x["e"] ** 2}
```
IDEA: 反彈高度和恢復係數有關。"""
# a table copied into a program: right on what she saw, nothing on anything else
TABLE_BOUNCE = """```python
SEEN = SEEN_HERE
def predict(x):
    return SEEN.get(round(x["height"], 3), {})
```
IDEA: 照抄表格。"""


class RunVM(AbstractComponent):
    """The workshop, run here: her program in a fresh Python, standard library only."""
    name = "VM"

    def __init__(self, tmp: Path):
        super().__init__()
        self.tmp, self.runs = tmp, []

    def define(self, dmz):
        dmz.capability("VM.Run", Schema.struct(name=str, code=str), "run", Risk.MEDIUM)

    def on_request(self, name, params):
        if name == "VM.Run":
            self.runs.append(params["code"])
            done = subprocess.run([sys.executable, "-I", "-c", params["code"]], capture_output=True, text=True,
                                  timeout=60, cwd=self.tmp)
            return Result.completed(source=self.name, value={"code": done.returncode, "stdout": done.stdout,
                                                             "stderr": done.stderr})
        return super().on_request(name, params)


class LawModel:
    def __init__(self):
        self.laws, self.law_prompts = [], []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        if system.startswith(LAW_PROMPT.split("{")[0]):
            self.law_prompts.append(system)
            return ModelReply(self.laws.pop(0) if self.laws else "I do not know.")
        return ModelReply("NONE")


class LawsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = LawModel()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.vm = RunVM(self.tmp)
        self.app.core.register(self.vm)
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.clock = self.clock
        drives.rng = random.Random(7)
        drives.inner.update(last_user=self.clock.t - 7200, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        drives.should_sleep = lambda away: False
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def observe_bounces(self, heights=(1.0, 2.0, 0.5)):
        for h in heights:
            result = world.run("bounce", {"height": h, "e": 0.6})
            self.drives._observe("bounce", result["params"], result["measured"])

    def test_the_error_is_relative_capped_and_counts_what_is_missing(self):
        self.assertEqual(error_of({"a": 2.0, "b": 1.0}, {"a": 2.0, "b": 1.0}), 0.0)
        self.assertEqual(error_of({"a": 3.0}, {"a": 2.0, "b": 1.0}), 0.75)  # a 50% off, b missing
        self.assertEqual(error_of({"a": 100.0}, {"a": 1.0}), 1.0)  # capped
        self.assertEqual(error_of({"error": "boom"}, {"a": 1.0}), 1.0)
        self.assertEqual(error_of(None, {"a": 1.0}), 1.0)

    def test_her_notebook_seeds_the_observations(self):
        self.drives.inner["lab"] = {"count": 2, "error": [], "found": [
            {"setup": "throw height=0 speed=10 angle=45 drag=0 gravity=9.81"},
            {"setup": "slope angle=30 mu_s=0.5 mu_k=0.4 length=2 gravity=9.81"}]}
        self.drives.inner.pop("laws", None)
        laws = self.drives._laws()
        self.assertEqual(laws["obs"]["throw"][0]["y"]["range"], world.run("throw", {})["measured"]["range"])
        self.assertEqual(laws["obs"]["slope"][0]["y"]["slides"], 1.0)  # a yes as 1

    def test_a_kind_with_three_experiments_and_no_law_is_due(self):
        drives = self.drives
        self.observe_bounces((1.0, 2.0))
        self.assertFalse(drives.should_theorize(7200))
        self.observe_bounces((0.5,))
        self.assertTrue(drives.should_theorize(7200))
        self.assertFalse(drives.should_theorize(60))  # the user is here

    def test_a_law_with_the_physics_right_is_kept_and_a_better_one_replaces_a_rough_one(self):
        drives = self.drives
        self.observe_bounces()
        self.model.laws = [ROUGH_BOUNCE]
        out = drives.theorize()
        self.assertFalse(out["kept"])  # half the measures missing: not close enough for a first law
        self.model.laws = [GOOD_BOUNCE]
        drives.inner["last_action"]["theorize"] = 0.0
        out = drives.theorize()
        self.assertTrue(out["kept"], out)
        self.assertIn("bounce", drives._laws()["due"])  # kept, but still far off: due again
        self.assertEqual(drives.law_for("bounce")["idea"], "每次反彈的高度是前一次的 e 平方倍。")
        self.assertIn("bounces", world.KINDS["bounce"]["measures"])  # it says nothing of these: not perfect
        self.assertGreater(out["error"], 0.0)
        # the fresh settings of each check were run for real and are observed now
        self.assertEqual(len(drives._laws()["obs"]["bounce"]), 3 + 2 * drives.law_checks)  # two checks
        # a worse one does not replace it; its prompt shows the law so far
        drives._laws()["due"] = ["bounce"]
        self.model.laws = [ROUGH_BOUNCE]
        out = drives.theorize()
        self.assertFalse(out["kept"])
        self.assertIn("Your law so far", self.model.law_prompts[-1])
        self.assertIn("Where it went most wrong", self.model.law_prompts[-1])  # what it missed: bounces, rest time
        self.assertIn("h * e ** 2", drives.law_for("bounce")["code"])
        report = growth.summary(drives.inner, self.clock.t)
        self.assertIn("bounce", report["laws"])
        self.assertIn("laws bounce", growth.line(report))

    def test_a_law_waits_for_the_workshop_to_boot(self):
        # 12-30 23:29: the VM was cold, 120 s ran out before it booted, and the law counted as one that does not run
        from aether.drives.making import VM_BOOT_WAIT
        waits = []
        real = self.drives.request
        def request(name, params):
            pending = real(name, params)
            if name == "VM.Run":
                inner = pending.wait
                pending.wait = lambda timeout=None: (waits.append(timeout), inner(timeout))[1]
            return pending
        self.drives.request = request
        self.drives._predict("def predict(x):\n    return {}\n", [{}])
        self.assertGreaterEqual(min(waits), VM_BOOT_WAIT)

    def test_a_law_that_never_came_stays_due(self):
        # 01-02 05:33: throw was due (kept at 46%); theorize took it off the list, the answer had no program,
        # and it returned with nothing recorded: throw was never due again
        drives = self.drives
        self.observe_bounces()
        self.model.laws = [GOOD_BOUNCE]
        self.assertTrue(drives.theorize()["kept"])
        self.assertIn("bounce", drives._laws()["due"])  # kept, still off
        self.model.laws = ["I would need to think about it more."]
        with self.assertLogs("aether", "WARNING"):
            self.assertIsNone(drives.theorize())
        self.assertIn("bounce", drives._laws()["due"])
        self.assertIn("no def predict", drives._laws()["failed"]["bounce"])
        self.model.laws = [ROUGH_BOUNCE]  # written and scored, not better: the law she has is still off, so due
        self.assertFalse(drives.theorize()["kept"])
        self.assertIn("bounce", drives._laws()["due"])
        self.assertNotIn("bounce", drives._laws()["failed"])

    def test_a_missing_law_goes_before_a_rewrite(self):
        drives = self.drives
        laws = drives._laws()
        laws["kinds"]["spring"] = [{"code": "def predict(x):\n    return {}", "error": 0.3, "misses": []}]
        laws["obs"]["spring"] = [{"x": {}, "y": {}}]
        laws["obs"]["throw"] = [{"x": {}, "y": {}}] * 3
        laws["due"] = ["spring"]
        self.assertEqual(drives._kind_to_theorize(), "throw")  # no law yet, enough experiments
        laws["kinds"]["throw"] = [{"code": "def predict(x):\n    return {}", "error": 0.4, "misses": []}]
        laws["due"] = ["spring", "throw"]
        self.assertEqual(drives._kind_to_theorize(), "spring")  # then the rewrites, in turn
        laws["due"] = []  # as it was live on 01-02: spring 28% and throw 46% had fallen off the list
        self.assertEqual(drives._kind_to_theorize(), "spring")
        self.assertEqual(sorted(laws["due"]), ["spring", "throw"])

    def test_why_a_law_did_not_run_is_kept_and_shown_to_her(self):
        # 12-31 11:30: a spring rewrite "did not run" with the workshop up, and nothing said why
        drives = self.drives
        self.observe_bounces()
        self.model.laws = ["IDEA: broken\n```python\ndef predict(x)\n    return {}\n```\n"]
        out = drives.theorize()
        self.assertIsNone(out["error"])
        self.assertIn("SyntaxError", out["why"])
        self.assertIn("did not run: ", drives._law_prompt("bounce"))
        self.model.laws = [GOOD_BOUNCE]
        self.assertTrue(drives.theorize()["kept"])
        self.assertNotIn("did not run", drives._law_prompt("bounce"))

    def test_her_laws_outlive_a_restart(self):
        # 12-30: "laws" had no default in the drives' state, and the loader keeps only known keys: the first
        # law she kept (throw) was gone after the 18:07 restart
        drives = self.drives
        self.observe_bounces()
        self.model.laws = [GOOD_BOUNCE]
        self.assertTrue(drives.theorize()["kept"])
        drives._save()
        drives.inner["laws"] = None
        drives._load()
        self.assertIn("h * e ** 2", drives.law_for("bounce")["code"])
        self.assertEqual(drives._laws()["kept"], 1)

    def test_a_table_copied_into_a_program_is_not_kept(self):
        drives = self.drives
        self.observe_bounces()
        seen = {round(o["x"]["height"], 3): o["y"] for o in drives._laws()["obs"]["bounce"]}
        self.model.laws = [TABLE_BOUNCE.replace("SEEN_HERE", repr(seen))]
        out = drives.theorize()
        self.assertFalse(out["kept"], out)
        self.assertEqual(out["fresh"], 1.0)  # nothing to say about settings she had not tried

    def test_a_law_that_does_not_run_is_not_kept(self):
        self.observe_bounces()
        self.model.laws = ["```python\ndef predict(x):\n    return 1/0\n```\nIDEA: 試試"]
        out = self.drives.theorize()
        self.assertFalse(out["kept"])
        self.assertIsNone(self.drives.law_for("bounce"))

    def test_in_an_experiment_her_law_predicts_too_and_a_miss_makes_it_due(self):
        drives = self.drives
        self.observe_bounces()
        self.model.laws = [GOOD_BOUNCE]
        self.assertTrue(drives.theorize()["kept"])
        drives._laws()["due"] = []
        result = world.run("bounce", {"height": 3.0, "e": 0.5})
        said = drives.law_in_experiment("bounce", result["params"], result["measured"])
        self.assertIn("Your own law for bounce", said)
        self.assertIn("first_bounce 0.75", said)
        self.assertEqual(drives.law_for("bounce")["uses"], 1)
        self.assertIn("bounce", drives._laws()["due"])  # it says nothing of bounces and rest time: a miss
        # no law yet for a kind: nothing said, the kind waits for a law
        result = world.run("pendulum", {})
        self.assertEqual(drives.law_in_experiment("pendulum", result["params"], result["measured"]), "")
        self.assertIn("pendulum", drives._laws()["due"])


if __name__ == "__main__":
    unittest.main()
