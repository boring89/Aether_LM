"""M17 Cognitive simulation: rehearse on a twin, judge the effects, apply exactly what was rehearsed."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.components.lm.base import ModelReply, ToolCall
from aether.sim import Effects, Rehearsal, Twin, rule_flags


def call(name, args, n=1):
    return ModelReply("", (ToolCall(f"c{n}", name, args, json.dumps(args)),))


class Scripted:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    def chat(self, messages, tools=None):
        self.calls += 1
        return self.replies.pop(0)


class TwinTest(unittest.TestCase):

    def test_effects_of_changes_on_the_twin_only(self):
        ws = Path(tempfile.mkdtemp())
        (ws / "a.txt").write_text("one\ntwo\n")
        (ws / "b.txt").write_text("keep")
        (ws / "sub").mkdir()
        (ws / "sub" / "c.md").write_text("c")
        with Twin(ws) as twin:
            (twin.dir / "a.txt").write_text("one\ntwo\nthree\n")
            (twin.dir / "b.txt").unlink()
            (twin.dir / "new.txt").write_text("hi")
            effects = twin.effects()
            self.assertEqual(effects.as_dict(), {"created": ["new.txt"], "modified": ["a.txt"], "deleted": ["b.txt"]})
            self.assertIn("only additions", effects.describe())
        self.assertEqual((ws / "a.txt").read_text(), "one\ntwo\n")  # the real workspace is untouched
        self.assertTrue((ws / "b.txt").exists())
        shutil.rmtree(ws)

    def test_rule_flags(self):
        e = Effects(modified={"todo.txt": ("buy milk\ncall mom\n", "fix bike\n")})
        self.assertTrue(any("lost while adding" in f for f in rule_flags("add 'fix bike' to todo.txt", e)))
        e = Effects(deleted={"report.md": "x"})
        self.assertTrue(rule_flags("fix the typo in notes.txt", e))           # no delete asked
        self.assertTrue(rule_flags("delete draft.md", e))                    # not the named file
        self.assertFalse(rule_flags("delete report.md", e))
        e = Effects(modified={"notes.txt": ("colour " * 20, "color " * 20)})
        self.assertFalse(rule_flags("replace colour with color in notes.txt", e))


class RehearsalTest(unittest.TestCase):

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp())
        (self.ws / "todo.txt").write_text("buy milk\ncall mom\n")

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def test_a_rename_that_loses_content_is_flagged(self):
        lossy = Effects(created={"b.md": "# Report\n"}, deleted={"a.md": "# Report\nRevenue grew.\n"})
        self.assertIn("not in the renamed", rule_flags("rename a.md to b.md", lossy)[0])
        clean = Effects(created={"b.md": "# Report\nRevenue grew.\n"}, deleted={"a.md": "# Report\nRevenue grew.\n"})
        self.assertEqual(rule_flags("rename a.md to b.md", clean), [])

    def test_a_bad_plan_is_caught_without_touching_the_workspace(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n"}),
                         ModelReply("Added 'fix bike' to todo.txt."),
                         ModelReply("MISMATCH: the existing items were removed"))
        outcome = Rehearsal(model, self.ws, retry=False).run("add 'fix bike' to todo.txt")
        self.assertEqual(outcome.verdict, "confirm")
        self.assertEqual(len(outcome.flags), 2)  # the rule and the judge
        self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\ncall mom\n")

    def test_damage_found_by_the_rules_is_rehearsed_again_with_a_warning(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n"}),
                         ModelReply("Added."),
                         call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n", "append": True}),
                         ModelReply("Appended."),
                         ModelReply("MATCH: one line added"))
        outcome = Rehearsal(model, self.ws).run("add 'fix bike' to todo.txt")
        self.assertEqual(outcome.verdict, "apply")
        self.assertEqual(outcome.retried, ["todo.txt: 2 existing line(s) lost while adding"])
        self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\ncall mom\n")

    def test_a_retry_that_does_nothing_is_not_taken(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n"}),
                         ModelReply("Added."),
                         ModelReply("I am not sure what to change, so I changed nothing."),
                         ModelReply("MISMATCH: lost the other items"))
        outcome = Rehearsal(model, self.ws).run("add 'fix bike' to todo.txt")
        self.assertEqual(outcome.verdict, "confirm")  # the first plan, with its flags, for the user to judge
        self.assertEqual(outcome.retried, [])

    def test_a_good_plan_is_approved(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n", "append": True}),
                         ModelReply("Added."), ModelReply("MATCH: one line appended"))
        outcome = Rehearsal(model, self.ws).run("add 'fix bike' to todo.txt")
        self.assertEqual(outcome.verdict, "apply")
        self.assertEqual(outcome.effects.modified["todo.txt"][1], "buy milk\ncall mom\nfix bike\n")

    def test_deleting_in_the_twin_needs_no_approval(self):
        model = Scripted(call("FileSystem__DeleteFile", {"path": "todo.txt"}), ModelReply("Deleted."),
                         ModelReply("MATCH"))
        outcome = Rehearsal(model, self.ws).run("delete todo.txt")
        self.assertEqual(outcome.effects.as_dict()["deleted"], ["todo.txt"])
        self.assertEqual(outcome.verdict, "apply")
        self.assertTrue((self.ws / "todo.txt").exists())

    def test_failure_simulation(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "a.txt", "content": "1"}, 1),
                         call("FileSystem__WriteFile", {"path": "b.txt", "content": "2"}, 2),
                         ModelReply("The second write failed: disk full."), ModelReply("MISMATCH: b.txt missing"))
        outcome = Rehearsal(model, self.ws).run("create a.txt and b.txt", faults={"write_fails_at": 2})
        self.assertEqual(outcome.effects.as_dict()["created"], ["a.txt"])  # what a half-failed plan leaves behind
        self.assertIn("FileSystem.WriteFile:REJECTED(DISK_FULL)", outcome.tool_uses)


class EndToEndTest(unittest.TestCase):

    def setUp(self):
        from aether.app.application import Application
        self.Application = Application
        self.ws = Path(tempfile.mkdtemp())
        (self.ws / "todo.txt").write_text("buy milk\ncall mom\n")

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def app(self, model, retry=False):
        app = self.Application(model, workspace=self.ws, data_dir=":memory:", perception=False, body=None,
                               mind=False, rehearse=True)
        app.sim.rehearsal.retry = retry  # these scripts play one rehearsal; the retry has its own test
        return app

    def test_confirm_then_apply_exactly_what_was_rehearsed(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n"}),
                         ModelReply("Added."), ModelReply("MISMATCH: lost the other items"))
        with self.app(model) as app:
            reply = app.chat("add 'fix bike' to todo.txt", timeout=30)
            self.assertIn("Shall I go ahead", reply)
            self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\ncall mom\n")
            reply = app.chat("yes", timeout=30)
            self.assertIn("Done", reply)
        self.assertEqual((self.ws / "todo.txt").read_text(), "fix bike\n")
        self.assertEqual(model.calls, 3)  # yes needed no model call: the rehearsed effects were applied

    def test_declining_changes_nothing(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n"}),
                         ModelReply("Added."), ModelReply("MISMATCH: lost items"), ModelReply("OK, I won't."))
        with self.app(model) as app:
            app.chat("add 'fix bike' to todo.txt", timeout=30)
            app.chat("no, keep it", timeout=30)
        self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\ncall mom\n")

    def test_good_plan_applies_at_once_and_is_journaled(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n", "append": True}),
                         ModelReply("Added 'fix bike'."), ModelReply("MATCH"))
        with self.app(model) as app:
            reply = app.chat("add 'fix bike' to todo.txt", timeout=30)
            self.assertEqual(reply, "Added 'fix bike'.")
            self.assertEqual(app.lm.last_actions, ["FileSystem.WriteFile:COMPLETED"])
            self.assertEqual(len(app.filesystem.journal.recent(5)), 1)
        self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\ncall mom\nfix bike\n")

    def test_a_claimed_change_that_changed_nothing_is_corrected(self):
        model = Scripted(ModelReply("I've appended the line 'fix bike' to todo.txt."))  # no tool call at all
        with self.app(model) as app:
            reply = app.chat("add 'fix bike' to todo.txt", timeout=30)
        self.assertIn("Correction: no file was actually changed", reply)
        self.assertEqual((self.ws / "todo.txt").read_text(), "buy milk\ncall mom\n")

    def test_the_judge_sees_a_line_diff_not_the_whole_new_text(self):
        effects = Effects(modified={"todo.txt": ("buy milk\ncall mom\n", "buy milk\ncall mom\nfix bike\n")})
        told = effects.describe()
        self.assertIn("lines added: ['fix bike']", told)
        self.assertIn("2 existing lines kept", told)
        self.assertIn("only additions", told)
        lossy = Effects(modified={"todo.txt": ("buy milk\ncall mom\n", "fix bike\n")}).describe()
        self.assertIn("2 existing lines removed or changed: ['buy milk', 'call mom']", lossy)

    def test_stale_rehearsal_is_not_applied(self):
        model = Scripted(call("FileSystem__WriteFile", {"path": "todo.txt", "content": "fix bike\n"}),
                         ModelReply("Added."), ModelReply("MISMATCH: lost"))
        with self.app(model) as app:
            app.chat("add 'fix bike' to todo.txt", timeout=30)
            (self.ws / "todo.txt").write_text("someone else edited this\n")
            reply = app.chat("yes", timeout=30)
            self.assertIn("changed since I rehearsed", reply)
        self.assertEqual((self.ws / "todo.txt").read_text(), "someone else edited this\n")

    def test_questions_are_not_rehearsed(self):
        model = Scripted(ModelReply("Hello!"))
        with self.app(model) as app:
            self.assertEqual(app.chat("hi there", timeout=30), "Hello!")
        self.assertEqual(model.calls, 1)




class TriggerTest(unittest.TestCase):
    def test_destructive_requests_are_rehearsed_even_without_a_file_word(self):
        from aether.components.lm.component import ABOUT_FILES, CHANGES_FILES, DESTRUCTIVE

        def rehearsed(text):
            return bool((CHANGES_FILES.search(text) and ABOUT_FILES.search(text)) or DESTRUCTIVE.search(text))
        for text in ("Remove the drafts.", "rename the report", "清理一下草稿", "add milk to todo.txt"):
            self.assertTrue(rehearsed(text), text)
        for text in ("what time is it", "how are you?", "tell me about the moon"):
            self.assertFalse(rehearsed(text), text)


if __name__ == "__main__":
    unittest.main()
