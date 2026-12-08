"""M23: grounding for self-changes, and a mood that changes what Aether does."""

import shutil
import tempfile
import unittest
from pathlib import Path

from aether.components.lm.base import ModelReply
from aether.drives import Drives
from aether.selfmod import SelfMod, Workspace, grounding
from test_m16 import block, make_repo
from test_m17 import Scripted, call
from test_m22 import Clock

SICK = {"total": 10, "unhealthy": 3, "quarantined": 1}


class GroundingTest(unittest.TestCase):
    def test_invented_standard_library_names_are_found_with_real_ones(self):
        problems = grounding.check_source("a.py", "import calendar\nfrom datetime import datetim\n"
                                                  "week = calendar.isocalendar(1)\n")
        self.assertEqual(len(problems), 2)
        self.assertIn("module 'datetime' has no 'datetim'", problems[0])
        self.assertIn("datetime", problems[0].split("Close names that exist:")[1])
        self.assertIn("module 'calendar' has no 'isocalendar'", problems[1])
        self.assertIn("does exist as: datetime.date.isocalendar", problems[1])  # real, only in the wrong place

    def test_real_code_passes(self):
        source = ("import os.path, time\nfrom datetime import datetime as dt\nimport json as j\n"
                  "def f(time):\n    return time.nothing\n"  # a parameter shadows the module
                  "x = os.path.join('a', 'b'); y = dt.now().isocalendar().week; z = j.dumps({})\n")
        self.assertEqual(grounding.check_source("a.py", source), [])

    def test_syntax_errors_are_reported(self):
        self.assertIn("syntax error", grounding.check_source("a.py", "def f(:\n    pass\n")[0])

    def test_findings_the_file_already_had_are_not_blamed_on_the_change(self):
        root = Path(tempfile.mkdtemp())
        try:
            old = "import socket\nfamily = socket.AF_NOT_ON_THIS_PLATFORM\n"
            (root / "a.py").write_text(old + "import time\nt = time.tm_week\n")
            problems = grounding.check(root, ["a.py"], {"a.py": old})
            self.assertEqual(len(problems), 1)
            self.assertIn("tm_week", problems[0])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_facts_from_a_failing_run(self):
        facts = grounding.facts("AttributeError: 'time.struct_time' object has no attribute 'tm_isoyearweek'\n"
                                "AttributeError: 'datetime.datetime' object has no attribute 'isoweek'\n"
                                "ImportError: cannot import name 'isoweek' from 'calendar' (/x/calendar.py)\n"
                                "AttributeError: 'Router' object has no attribute 'zap'\n")
        self.assertEqual(len(facts), 3)  # nothing is said about classes that are not standard library
        self.assertIn("tm_yday", facts[0])
        self.assertIn("isocalendar", facts[1])
        self.assertIn("module 'calendar' has no 'isoweek'", facts[2])

    def test_modules_that_act_on_import_are_never_imported(self):
        self.assertIsNone(grounding.stdlib("antigravity"))
        self.assertIsNone(grounding.stdlib("requests"))


class GroundedProposalTest(unittest.TestCase):
    def setUp(self):
        self.repo = make_repo()
        self.self = SelfMod(Workspace(self.repo, self.repo.parent / "selfmod"), model=None)

    def tearDown(self):
        shutil.rmtree(self.repo.parent, ignore_errors=True)

    def test_an_invented_api_is_caught_before_the_tests_and_fixed_from_the_facts(self):
        wrong = block("src/aether/mind/greet.py", "def greet(name):\n    return f'Hello, {name}.'",
                      "import calendar\n\ndef greet(name):\n    return f'Hello, {name}. Week {calendar.isoweek()}.'")
        right = block("src/aether/mind/greet.py", "import calendar\n", "import datetime\n") + block(
            "src/aether/mind/greet.py", "calendar.isoweek()", "datetime.date.today().isocalendar().week")
        seen = []

        class Corrected:
            def chat(self, messages, tools=None):
                seen.append(messages[0]["content"])
                return ModelReply(right)

        self.self.model = Corrected()
        proposal = self.self.propose("say the week", ["src/aether/mind/greet.py"], wrong)
        self.assertEqual(proposal["status"], "ready", proposal.get("why"))
        self.assertIn("module 'calendar' has no 'isoweek'", proposal["grounded"][0])
        self.assertIn("checked against the real Python standard library", seen[0])
        self.assertEqual(proposal["tests"]["attempt"], 2)  # the first attempt never reached the suite


    def test_a_model_that_stops_answering_is_a_failed_proposal_not_a_crash(self):
        from aether.components.lm.base import ModelError

        class Gone:
            def chat(self, messages, tools=None):
                raise ModelError("cannot reach llama-server (ReadTimeout)")

        self.self.model = Gone()
        proposal = self.self.propose("say the week", ["src/aether/mind/greet.py"])
        self.assertEqual(proposal["status"], "failed")
        self.assertIn("did not answer", proposal["why"][0])
        from test_m16 import sh
        self.assertNotIn("aether/self/", sh(self.repo, "branch"))

    def test_a_file_the_proposal_created_may_be_written_again_in_full(self):
        from aether.selfmod import apply_edits
        from test_m16 import sh
        base = sh(self.repo, "rev-parse", "HEAD").strip()
        new = "FILE: tests/test_new.py\n<<<<<<< SEARCH\n=======\n{}\n>>>>>>> REPLACE\n"
        self.assertEqual(apply_edits(self.repo, new.format("x = 1"), base=base), (["tests/test_new.py"], []))
        self.assertEqual(apply_edits(self.repo, new.format("x = 2"), base=base), (["tests/test_new.py"], []))
        self.assertEqual((self.repo / "tests/test_new.py").read_text(), "x = 2\n")
        old = new.replace("tests/test_new.py", "tests/test_greet.py").format("x = 3")  # a file that was there
        self.assertIn("exists", apply_edits(self.repo, old, base=base)[1][0])


class StanceTest(unittest.TestCase):
    def test_a_healthy_aether_is_not_cautious(self):
        stance = Drives(clock=Clock(), health=lambda: {"total": 10, "unhealthy": 0}).stance()
        self.assertFalse(stance["cautious"] or stance["disclose"] or stance["low"])

    def test_a_sick_aether_is_cautious_and_says_so(self):
        stance = Drives(clock=Clock(), health=lambda: SICK).stance()
        self.assertTrue(stance["cautious"] and stance["disclose"] and stance["low"])
        self.assertIn("not working properly", stance["reasons"][0])
        self.assertIn("不對勁", stance["feel_zh"])

    def test_bad_results_make_it_cautious_without_disclosing(self):
        drives = Drives(clock=Clock())
        drives.inner["outcomes"] = [[-1.0, 0.8]] * 10
        stance = drives.stance()
        self.assertTrue(stance["cautious"])
        self.assertFalse(stance["disclose"])


class MoodChangesBehaviourTest(unittest.TestCase):
    def setUp(self):
        from aether.app.application import Application
        self.Application = Application
        self.ws = Path(tempfile.mkdtemp())
        (self.ws / "todo.txt").write_text("buy milk\n")

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def app(self, model, sick):
        app = self.Application(model, workspace=self.ws, data_dir=":memory:", perception=False, body=None,
                               mind=False, rehearse=True, drives=True)
        app.sim.rehearsal.retry = False
        app.drives.tick_interval = 3600
        app.drives.model = None
        app.drives.health_source = lambda: SICK if sick else {"total": 10, "unhealthy": 0}
        return app

    def good_plan(self):
        return Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n", "append": True}),
                        ModelReply("Added 'fix bike'."), ModelReply("MATCH"))

    def test_a_clean_rehearsal_is_applied_at_once_when_well(self):
        with self.app(self.good_plan(), sick=False) as app:
            self.assertEqual(app.chat("add 'fix bike' to todo.txt", timeout=30), "Added 'fix bike'.")
        self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\nfix bike\n")

    def test_a_clean_rehearsal_still_asks_when_unwell(self):
        with self.app(self.good_plan(), sick=True) as app:
            reply = app.chat("add 'fix bike' to todo.txt", timeout=30)
            self.assertIn("not at my best", reply)
            self.assertIn("Shall I go ahead", reply)
            self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\n")
            self.assertIn("Done", app.chat("yes", timeout=30))
        self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\nfix bike\n")

    def test_it_tells_the_user_once_that_something_is_wrong(self):
        model = Scripted(ModelReply("Paris."), ModelReply("Berlin."))
        with self.app(model, sick=True) as app:
            first = app.chat("capital of France?", timeout=30)
            second = app.chat("capital of Germany?", timeout=30)
        self.assertIn("part of me is not working properly", first)
        self.assertEqual(second, "Berlin.")

    def test_it_does_not_say_it_is_fine_when_it_is_not(self):
        seen = []

        class Cheerful:
            def chat(self, messages, tools=None):
                seen.append(messages[-1]["content"])
                return ModelReply("我很好，一切平靜。")

        with self.app(Cheerful(), sick=True) as app:
            reply = app.chat("你現在感覺如何？", timeout=30)
        self.assertTrue(reply.startswith("老實說，我現在覺得"))
        self.assertIn("運作不正常", reply)
        self.assertIn("Your actual state right now", seen[0])  # the true state was put next to the question

    def test_a_well_aether_answers_as_the_model_says(self):
        with self.app(Scripted(ModelReply("I feel calm.")), sick=False) as app:
            self.assertEqual(app.chat("how are you?", timeout=30), "I feel calm.")


if __name__ == "__main__":
    unittest.main()
