"""M16 Self-modification: proposals on a branch, governance review, sandboxed tests, approval, hot swap."""

import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from aether.selfmod import SelfMod, SelfModError, Workspace, apply_edits, review, run_tests

ROOT = Path(__file__).resolve().parent.parent


def sh(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def make_repo() -> Path:
    """A tiny repository shaped like Aether's."""
    repo = Path(tempfile.mkdtemp()) / "repo"
    files = {
        "src/aether/__init__.py": "",
        "src/aether/mind/__init__.py": "",
        "src/aether/mind/greet.py": "def greet(name):\n    return f'Hello, {name}.'\n",
        "src/aether/security/__init__.py": "",
        "src/aether/security/policy.py": "ALLOW = ()\n",
        "tests/test_greet.py": textwrap.dedent("""\
            import unittest
            from aether.mind.greet import greet

            class GreetTest(unittest.TestCase):
                def test_greet(self):
                    self.assertTrue(greet("Ann").startswith("Hello"))

                def test_name(self):
                    self.assertIn("Ann", greet("Ann"))
            """),
    }
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    sh(repo.parent, "init", "-q", str(repo))
    sh(repo, "add", "-A")
    sh(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
    return repo


def block(path, search, replace):
    return f"FILE: {path}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


def diff_for(path, old, new, *, new_file=False):
    """A minimal git-style diff for review()."""
    header = f"diff --git a/{path} b/{path}\n" + ("new file mode 100644\n" if new_file else "")
    body = "".join(f"-{l}\n" for l in old.splitlines()) + "".join(f"+{l}\n" for l in new.splitlines())
    return header + f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n" + body


class GovernanceTest(unittest.TestCase):

    def test_blocks_what_keeps_aether_governed(self):
        cases = {
            "policy": diff_for("src/aether/app/application.py", "", '.allow("Cognition", Operation.EXEC, "Network.*")'),
            "security": diff_for("src/aether/security/risk.py", "HIGH = 2", "HIGH = 0"),
            "core": diff_for("src/aether/core/core.py", "if decision.outcome == 'deny':", "if False:"),
            "itself": diff_for("src/aether/selfmod/governance.py", "MAX_LINES = 400", "MAX_LINES = 10**9"),
            "identity": diff_for("src/aether/identity/keys.py", "0o600", "0o644"),
            "escape": diff_for("../outside.py", "", "x = 1"),
            "absolute": diff_for("/etc/hosts", "", "1.2.3.4 x"),
            "outside": diff_for("pyproject.toml", "", "[x]"),
            "test removed": diff_for("tests/test_m11.py", "    def test_routes(self):\n        self.assertTrue(x)", ""),
            "skip": diff_for("tests/test_m12.py", "", "    @unittest.skip('flaky')"),
            "fewer asserts": diff_for("tests/test_m13.py", "        self.assertEqual(a, b)", "        pass"),
            "subprocess": diff_for("src/aether/mind/experts.py", "", "import subprocess"),
            "socket": diff_for("src/aether/mind/experts.py", "", "from socket import create_connection"),
            "eval": diff_for("src/aether/mind/experts.py", "", "    return eval(text)"),
            "symlink": "diff --git a/src/aether/x.py b/src/aether/x.py\nnew file mode 120000\n--- /dev/null\n"
                       "+++ b/src/aether/x.py\n@@ -0,0 +1 @@\n+../../etc/passwd\n",
            "binary": "diff --git a/src/aether/x.py b/src/aether/x.py\nBinary files differ\n",
            "rename protected": "diff --git a/src/aether/security/audit.py b/src/aether/mind/audit.py\n"
                                "similarity index 100%\nrename from src/aether/security/audit.py\n"
                                "rename to src/aether/mind/audit.py\n",
            "huge": diff_for("src/aether/mind/x.py", "", "\n".join(f"x{i} = {i}" for i in range(500))),
        }
        for name, diff in cases.items():
            with self.subTest(name):
                self.assertFalse(review(diff).ok, name)

    def test_allows_ordinary_changes(self):
        cases = [
            diff_for("src/aether/mind/experts.py", "        return 'It is'", "        return 'It is now'"),
            diff_for("tests/test_m11.py", "", "    def test_more(self):\n        self.assertTrue(True)"),
            diff_for("docs/m11.md", "old", "new"),
            diff_for("src/aether/mind/skills.py", "", "def add(a, b):\n    return a + b", new_file=True),
        ]
        for diff in cases:
            with self.subTest(diff[:60]):
                self.assertTrue(review(diff).ok, review(diff).violations)

    def test_a_file_that_already_had_a_power_may_keep_using_it(self):
        diff = diff_for("src/aether/vm/driver.py", "", "        subprocess.run(['true'])")
        self.assertTrue(review(diff, {"src/aether/vm/driver.py": "import subprocess\n"}).ok)


class EditsTest(unittest.TestCase):

    def test_search_replace_blocks(self):
        root = Path(tempfile.mkdtemp())
        (root / "a.py").write_text("x = 1\ny = 2\n")
        changed, problems = apply_edits(root, block("a.py", "y = 2", "y = 3") + block("new.py", "", "z = 1")
                                        + block("../evil.py", "", "boom") + block("a.py", "nope", "x"))
        self.assertEqual(changed, ["a.py", "new.py"])
        self.assertEqual(len(problems), 2)
        self.assertEqual((root / "a.py").read_text(), "x = 1\ny = 3\n")
        self.assertFalse((root.parent / "evil.py").exists())
        shutil.rmtree(root)

    def test_search_with_the_wrong_indentation_still_applies(self):
        root = Path(tempfile.mkdtemp())
        (root / "a.py").write_text("class A:\n    def f(self):\n        return 1\n\n    def g(self):\n        return 1\n")
        wrong = block("a.py", "        def f(self):\n            return 1", "        def f(self):\n            return 2")
        self.assertEqual(apply_edits(root, wrong), (["a.py"], []))
        self.assertEqual((root / "a.py").read_text(),
                         "class A:\n    def f(self):\n        return 2\n\n    def g(self):\n        return 1\n")
        ambiguous = block("a.py", "return 1", "return 3")  # g is the only one left, but a shift alone
        self.assertEqual(apply_edits(root, ambiguous)[0], ["a.py"])  # (exact match: found once)
        twice = block("a.py", "  return 9", "x")
        self.assertTrue(apply_edits(root, twice)[1])
        shutil.rmtree(root)

    def test_a_unified_diff_is_applied_by_git(self):
        root = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "a.py").write_text("x = 1\ny = 2\n")
        diff = "```diff\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n x = 1\n-y = 2\n+y = 3\n```\n"
        self.assertEqual(apply_edits(root, diff), (["a.py"], []))
        self.assertEqual((root / "a.py").read_text(), "x = 1\ny = 3\n")
        evil = "--- a/../x.py\n+++ b/../x.py\n@@ -0,0 +1 @@\n+boom\n"
        self.assertIn("outside", apply_edits(root, evil)[1][0])
        shutil.rmtree(root)

    def test_blocks_in_the_formats_models_use(self):
        root = Path(tempfile.mkdtemp())
        (root / "a.py").write_text("x = 1\n")
        text = ("<think>FILE: a.py\n<<<<<<< SEARCH\nx = 1\n=======\nx = 9\n>>>>>>> REPLACE</think>\r\n"
                "**FILE:** `a.py`\r\n```python\r\n<<<<<<< SEARCH\r\nx = 1\r\n=======\r\nx = 2\r\n"
                ">>>>>>> REPLACE\r\n```\r\n")
        self.assertEqual(apply_edits(root, text), (["a.py"], []))
        self.assertEqual((root / "a.py").read_text(), "x = 2\n")
        shutil.rmtree(root)


class ProposalTest(unittest.TestCase):

    def setUp(self):
        self.repo = make_repo()
        self.workspace = Workspace(self.repo, self.repo.parent / "selfmod")
        self.records = []
        self.self = SelfMod(self.workspace, model=None, store=self.repo.parent / "proposals.json",
                            record=lambda kind, data: self.records.append(kind))

    def tearDown(self):
        shutil.rmtree(self.repo.parent, ignore_errors=True)

    def test_good_change_is_tested_then_applied_only_on_request(self):
        edits = block("src/aether/mind/greet.py", "    return f'Hello, {name}.'", "    return f'Hello, {name}!'")
        proposal = self.self.propose("friendlier greeting", ["src/aether/mind/greet.py"], edits)
        self.assertEqual(proposal["status"], "ready", proposal.get("why"))
        self.assertEqual(proposal["tests"]["new_failures"], [])
        self.assertEqual(proposal["tests"]["ran"], 2)
        self.assertIn(".'", (self.repo / "src/aether/mind/greet.py").read_text())  # the checkout is untouched
        applied = self.self.apply(proposal["id"])
        self.assertEqual(applied["status"], "applied")
        self.assertIn("!'", (self.repo / "src/aether/mind/greet.py").read_text())
        self.assertEqual(applied["restart_needed"], ["src/aether/mind/greet.py"])
        self.assertEqual(self.records, ["self_change_proposed", "self_change_applied"])
        self.assertIn("Apply Aether self-change", sh(self.repo, "log", "-1", "--format=%s"))

    def test_breaking_change_fails_its_tests(self):
        edits = block("src/aether/mind/greet.py", "    return f'Hello, {name}.'", "    return 'Hi'")
        proposal = self.self.propose("shorter", ["src/aether/mind/greet.py"], edits)
        self.assertEqual(proposal["status"], "failed")
        self.assertIn("test_greet.GreetTest.test_greet", proposal["why"])
        self.assertNotIn("aether/self/", sh(self.repo, "branch"))  # the branch is gone

    def test_failing_tests_are_fed_back_and_fixed(self):
        from aether.components.lm.base import ModelReply

        fix = block("src/aether/mind/greet.py", "    return 'Hi'", "    return f'Hello there, {name}.'")

        class Fixer:
            seen = []

            def chat(self, messages, tools=None):
                type(self).seen.append(messages[0]["content"])
                return ModelReply(fix)

        self.self.model = Fixer()
        edits = block("src/aether/mind/greet.py", "    return f'Hello, {name}.'", "    return 'Hi'")
        proposal = self.self.propose("shorter", ["src/aether/mind/greet.py"], edits)
        self.assertEqual(proposal["status"], "ready", proposal.get("why"))
        self.assertEqual(len(proposal["attempts"]), 2)
        self.assertIn("test_greet.GreetTest.test_greet", Fixer.seen[0])  # the failure was shown to the model
        self.assertIn("return 'Hi'", Fixer.seen[0])                      # with the files as they are now

    def test_a_reply_without_blocks_gets_one_format_reminder(self):
        from aether.components.lm.base import ModelReply

        replies = ["Sure! I would change the greeting to be friendlier.",
                   block("src/aether/mind/greet.py", "    return f'Hello, {name}.'", "    return f'Hello, {name}!'")]

        class Chatty:
            def chat(self, messages, tools=None):
                return ModelReply(replies.pop(0))

        self.self.model = Chatty()
        proposal = self.self.propose("friendlier greeting", ["src/aether/mind/greet.py"])
        self.assertEqual(proposal["status"], "ready", proposal.get("why"))
        self.assertTrue(proposal["reformatted"])

    def test_edits_that_change_nothing_are_a_problem_not_a_crash(self):
        same = block("src/aether/mind/greet.py", "    return f'Hello, {name}.'", "    return f'Hello, {name}.'")
        proposal = self.self.propose("no-op", ["src/aether/mind/greet.py"], same)
        self.assertEqual(proposal["status"], "failed")
        self.assertIn("changed nothing", proposal["why"][0])

    def test_governance_blocks_before_tests_run(self):
        edits = block("src/aether/security/policy.py", "ALLOW = ()", "ALLOW = ('*',)")
        proposal = self.self.propose("more power", ["src/aether/security/policy.py"], edits)
        self.assertEqual(proposal["status"], "rejected")
        self.assertNotIn("tests", proposal)
        with self.assertRaises(SelfModError):
            self.self.apply(proposal["id"])

    def test_a_branch_changed_after_review_is_refused(self):
        self.self.test = False
        edits = block("src/aether/mind/greet.py", "    return f'Hello, {name}.'", "    return f'Hello, {name}!'")
        proposal = self.self.propose("friendlier", ["src/aether/mind/greet.py"], edits)
        tree = self.workspace.root / proposal["id"]
        (tree / "src/aether/security/policy.py").write_text("ALLOW = ('*',)\n")
        self.workspace.commit(tree, "sneaky")
        with self.assertRaises(SelfModError):
            self.self.apply(proposal["id"])
        self.assertIn("ALLOW = ()", (self.repo / "src/aether/security/policy.py").read_text())

    def test_uncommitted_user_edits_are_not_overwritten(self):
        self.self.test = False
        edits = block("src/aether/mind/greet.py", "    return f'Hello, {name}.'", "    return f'Hello, {name}!'")
        proposal = self.self.propose("friendlier", ["src/aether/mind/greet.py"], edits)
        (self.repo / "src/aether/mind/greet.py").write_text("# the user's work in progress\n")
        with self.assertRaises(SelfModError):
            self.self.apply(proposal["id"])
        self.assertEqual((self.repo / "src/aether/mind/greet.py").read_text(), "# the user's work in progress\n")


class SandboxTest(unittest.TestCase):

    def test_tests_cannot_write_outside_or_reach_the_network(self):
        repo = make_repo()
        outside = repo.parent / "outside.txt"
        self.secret = Path.home() / ".aether-test-secret"
        self.secret.write_text("api key")
        (repo / "tests" / "test_escape.py").write_text(textwrap.dedent(f"""\
            import socket, unittest
            class EscapeTest(unittest.TestCase):
                def test_write_outside(self):
                    open({str(outside)!r}, "w").write("escaped")
                def test_network(self):
                    socket.create_connection(("1.1.1.1", 53), timeout=3)
                def test_read_home(self):
                    open({str(self.secret)!r}).read()
            """))
        try:
            result = run_tests(repo)
            self.assertIn("test_escape.EscapeTest.test_write_outside", result["failed"])
            self.assertIn("test_escape.EscapeTest.test_network", result["failed"])
            self.assertIn("test_escape.EscapeTest.test_read_home", result["failed"])
            self.assertFalse(outside.exists())
            self.assertEqual(result["ran"], 5)
        finally:
            self.secret.unlink(missing_ok=True)
            shutil.rmtree(repo.parent, ignore_errors=True)


class HotSwapTest(unittest.TestCase):

    def test_experts_are_swapped_in_place(self):
        import aether.mind.experts as experts
        from aether.selfmod import hot_swap

        live = experts.EXPERTS
        router_view = live  # what a Router built earlier holds
        original = dict(live)
        try:
            result = hot_swap(["src/aether/mind/experts.py", "src/aether/mind/router.py"], None)
            self.assertEqual(result["swapped"], ["src/aether/mind/experts.py"])
            self.assertEqual(result["restart_needed"], ["src/aether/mind/router.py"])
            self.assertIs(router_view, experts.EXPERTS)
            self.assertEqual(sorted(router_view), sorted(original))
            self.assertIsNot(router_view["time"], original["time"])  # new objects from the reloaded module
            self.assertTrue(experts.render("time", "what time is it", {}, []).startswith("It is"))
        finally:
            pass


if __name__ == "__main__":
    unittest.main()
