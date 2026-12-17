"""M43 S4: hot swap of one component, and updates that go in without a restart."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aether import updates
from aether.core import Schema
from aether.core.hotswap import HotSwappable, SwapRefused, reload_package, respawn, swappable
from aether.security import Risk
from aether.spine import SpineComponent
from test_m24 import AppCase


def repo_with(tmp: Path, files: dict[str, str]) -> tuple[Path, str, str]:
    root = tmp / "repo"
    root.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q", "-b", "main")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (root / "README").write_text("x\n")
    run("add", "README")
    run("commit", "-qm", "base")
    base = updates.git(root, "rev-parse", "HEAD")
    run("checkout", "-qb", "next")
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    run("add", "-A")
    run("commit", "-qm", "next")
    commit = updates.git(root, "rev-parse", "HEAD")
    run("checkout", "-q", "main")
    return root, base, commit



class ReloadOrderTest(unittest.TestCase):
    def test_a_module_binds_the_new_code_of_what_it_imports(self):
        import importlib, sys, tempfile, time
        from pathlib import Path
        root = Path(tempfile.mkdtemp())
        pkg = root / "swappkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("from .user import use\nfrom .helper import f\n")
        (pkg / "helper.py").write_text("def f():\n    return 'old'\n")
        (pkg / "user.py").write_text("from .helper import f\n\ndef use():\n    return f()\n")
        sys.path.insert(0, str(root))
        try:
            importlib.import_module("swappkg")
            self.assertEqual(sys.modules["swappkg.user"].use(), "old")
            time.sleep(1.1)  # a new mtime, so the cached bytecode is not reused
            (pkg / "helper.py").write_text("def f(kind='goal'):\n    return 'new'\n")
            reload_package("swappkg")
            self.assertEqual(sys.modules["swappkg.user"].use(), "new")
            self.assertIs(sys.modules["swappkg.user"].f, sys.modules["swappkg.helper"].f)
        finally:
            sys.path.remove(str(root))
            for name in [n for n in sys.modules if n == "swappkg" or n.startswith("swappkg.")]:
                del sys.modules[name]

class SwapTest(AppCase):
    def test_spine_is_swapped_keeps_its_plans_and_answers(self):
        old = self.app.spine
        made = self.drives.request("Spine.Plan", {"goal": "g", "needs": "knowledge"}).wait(10)
        self.assertTrue(made.ok, made)
        self.assertTrue(swappable(old))
        reload_package("aether.spine")
        new = respawn(old)
        self.assertIsNot(type(new), type(old))  # the reloaded class
        self.assertEqual(new.folder, old.folder)  # built with the same arguments
        self.app.core.replace(old, new)
        self.assertIs(self.app.core.components.get("Spine"), new)
        step = self.drives.request("Spine.Step", {"plan_id": made.value["plan_id"]}).wait(10)
        self.assertEqual(step.value["state"], "STEP")  # the plan came back from disk
        self.assertIn(("swapped", "Spine"), [(e.get("kind"), e.get("component"))
                                             for e in self.app.security.audit.entries()])

    def test_a_changed_shape_is_refused_and_the_old_one_keeps_running(self):
        old = self.app.spine

        class Wider(SpineComponent):
            def define(self, dmz):
                super().define(dmz)
                dmz.capability("Spine.Extra", Schema.struct(x=int), "more", Risk.LOW)

        with self.assertRaisesRegex(SwapRefused, "Spine.Extra"):
            self.app.core.replace(old, Wider(old.folder))
        self.assertIs(self.app.core.components.get("Spine"), old)
        self.assertTrue(self.drives.request("Spine.Plan", {"goal": "g"}).wait(10).ok)

    def test_core_parts_never_mix_it_in(self):
        self.assertFalse(swappable(self.app.drives))
        self.assertFalse(swappable(self.app.guard))
        with self.assertRaises(SwapRefused):
            respawn(self.app.drives)

    def test_the_init_arguments_are_the_callers(self):
        class Base(HotSwappable):
            def __init__(self, a, b=2):
                self.a, self.b = a, b

        class Child(Base):
            def __init__(self, a):
                super().__init__(a, b=5)

        self.assertEqual(Child(1)._spawn_args, ((1,), {}))


class HotUpdateTest(AppCase):
    def setUp(self):
        super().setUp()
        self.data = self.tmp / "updates-data"

    def stage(self, files):
        root, base, commit = repo_with(self.tmp, files)
        updates.stage(root, self.data, commit, "test", "OK")
        return root, commit

    def test_a_spine_change_goes_in_at_once(self):
        root, commit = self.stage({"src/aether/spine/planner.py": "# new\n", "docs/m43.md": "doc\n"})
        old = self.app.spine
        seen = []
        done = updates.apply_hot(root, self.data, self.app.core, lambda o, n: seen.append((o, n)))
        self.assertTrue(done["hot"])
        self.assertEqual(done["swapped"], ["Spine"])
        self.assertIsNot(self.app.core.components.get("Spine"), old)
        self.assertIs(seen[0][0], old)
        self.assertEqual(updates.git(root, "rev-parse", "HEAD"), commit)
        self.assertIsNone(updates.pending(self.data))

    def test_the_daemon_check_records_it_and_the_app_follows_the_swap(self):
        from types import SimpleNamespace
        from unittest import mock
        from aether import daemon as daemon_module
        root, commit = self.stage({"src/aether/spine/component.py": "# new\n"})
        old = self.app.spine
        with mock.patch.object(daemon_module.settings, "DATA_DIR", self.data):
            done = daemon_module._hot_updates(SimpleNamespace(app=self.app), root=root)()
        self.assertTrue(done["hot"])
        self.assertIsNot(self.app.spine, old)
        self.assertIs(self.app.spine, self.app.core.components.get("Spine"))
        entry = self.app.identity.log.last("updated")["data"]
        self.assertEqual((entry["hot"], entry["swapped"], entry["to"]), (True, ["Spine"], commit[:10]))

    def test_docs_and_tests_alone_go_in_with_nothing_swapped(self):
        root, commit = self.stage({"docs/m26.md": "log\n", "tests/test_x.py": "\n", "scripts/x.py": "\n"})
        done = updates.apply_hot(root, self.data, self.app.core)
        self.assertEqual((done["hot"], done["swapped"]), (True, []))
        self.assertEqual(updates.git(root, "rev-parse", "HEAD"), commit)

    def test_what_must_wait_for_her_sleep(self):
        cases = {
            "src/aether/drives/goals.py": "Core",
            "src/aether/guard/exam.py": "Guard",
            "src/aether/library/store.py": "no component of its own",
            "src/aether/nowhere/x.py": "no module",
        }
        for path, why in cases.items():
            with self.subTest(path=path):
                shutil.rmtree(self.tmp / "repo", ignore_errors=True)
                root, _ = self.stage({path: "# x\n"})
                self.assertIsNone(updates.apply_hot(root, self.data, self.app.core))
                record = updates.pending(self.data)
                self.assertIn(why, record["hot"])
                self.assertIsNone(updates.apply_hot(root, self.data, self.app.core))  # asked once
                self.assertNotEqual(updates.git(root, "rev-parse", "HEAD"), record["commit"])

    def test_a_refused_swap_after_the_move_waits_for_sleep_on_disk(self):
        root, commit = self.stage({"src/aether/spine/planner.py": "# new\n"})
        real = SpineComponent.define

        def wider(self, dmz):
            real(self, dmz)
            dmz.capability("Spine.Extra", Schema.struct(x=int), "more", Risk.LOW)

        import aether.core.hotswap as hotswap
        original = hotswap.respawn

        def respawn_wider(old):
            new = original(old)
            type(new).define = wider
            return new

        hotswap.respawn = respawn_wider
        try:
            done = updates.apply_hot(root, self.data, self.app.core)
        finally:
            hotswap.respawn = original
            reload_package("aether.spine")
        self.assertFalse(done["hot"])
        self.assertIn("Spine.Extra", done["refused"])
        record = updates.pending(self.data)
        self.assertEqual((record["base"], record["commit"], record["on_disk"]), (commit, commit, True))
        self.assertEqual(updates.apply(root, self.data)["commit"], commit)  # her sleep: nothing to move, a restart


if __name__ == "__main__":
    unittest.main()
