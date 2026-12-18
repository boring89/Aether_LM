"""M43 S2: updates applied at sleep (a temp git repository stands in for the running checkout)."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aether import updates
from test_m24 import AppCase


def repo(tmp: Path) -> tuple[Path, str, str]:
    root = tmp / "repo"
    root.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q", "-b", "main")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (root / "a.txt").write_text("one\n")
    run("add", "a.txt")
    run("commit", "-qm", "one")
    base = updates.git(root, "rev-parse", "HEAD")
    run("checkout", "-qb", "next")
    (root / "a.txt").write_text("two\n")
    run("commit", "-qam", "two")
    nxt = updates.git(root, "rev-parse", "HEAD")
    run("checkout", "-q", "main")
    return root, base, nxt


def conversation(path: Path, role: str) -> Path:
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT)")
        db.execute("INSERT INTO messages (role, content) VALUES (?, 'x')", (role,))
    return path


class UpdatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m43-upd-"))
        self.root, self.base, self.next = repo(self.tmp)
        self.data = self.tmp / "data"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stage_then_apply_is_a_fast_forward(self):
        record = updates.stage(self.root, self.data, "next", "two", "OK")
        self.assertEqual((record["base"], record["commit"]), (self.base, self.next))
        self.assertEqual(updates.pending(self.data)["what"], "two")
        done = updates.apply(self.root, self.data)
        self.assertEqual(updates.git(self.root, "rev-parse", "HEAD"), self.next)
        self.assertEqual((self.root / "a.txt").read_text(), "two\n")
        self.assertIsNone(updates.pending(self.data))
        self.assertEqual(len(list((self.data / "updates" / "applied").glob("*.json"))), 1)
        self.assertIn("applied", done)

    def test_only_what_adds_to_head_and_only_a_clean_unmoved_checkout(self):
        subprocess.run(["git", "-C", str(self.root), "checkout", "-q", "next"], check=True)
        with self.assertRaises(subprocess.CalledProcessError):  # main is behind next: not a fast-forward
            updates.stage(self.root, self.data, "main", "back", "OK")
        subprocess.run(["git", "-C", str(self.root), "checkout", "-q", "main"], check=True)
        updates.stage(self.root, self.data, "next", "two", "OK")
        (self.root / "a.txt").write_text("changed by hand\n")
        with self.assertRaisesRegex(RuntimeError, "changes of its own"):
            updates.apply(self.root, self.data)
        subprocess.run(["git", "-C", str(self.root), "checkout", "-q", "--", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-q", "--allow-empty", "-m", "moved"], check=True)
        with self.assertRaisesRegex(RuntimeError, "moved"):
            updates.apply(self.root, self.data)

    def test_a_commit_already_on_disk_is_staged_against_what_runs(self):
        # 12-18: committed in the live checkout, so HEAD is the new code but the daemon still runs the old
        updates.mark_running(self.root, self.data, self.base)
        subprocess.run(["git", "-C", str(self.root), "merge", "-q", "--ff-only", "next"], check=True)
        record = updates.stage(self.root, self.data, "next", "two", "OK")
        self.assertEqual(record["base"], self.base)  # not HEAD: the diff is what runs → what will run
        self.assertEqual(updates.changed_files(self.root, record["base"], record["commit"]), ["a.txt"])
        subprocess.run(["git", "-C", str(self.root), "commit", "-q", "--allow-empty", "-m", "a log entry"],
                       check=True)  # and the checkout may move on past it
        done = updates.apply(self.root, self.data)  # nothing to merge: only the restart is owed
        self.assertEqual(done["commit"], self.next)
        self.assertIsNone(updates.pending(self.data))

    def test_the_restart_rules(self):
        db = conversation(self.tmp / "c.db", "assistant")
        idle = lambda: False  # noqa: E731
        self.assertIsNone(updates.why_not(self.data, db, idle, idle))
        self.assertEqual(updates.why_not(self.data, db, lambda: True, idle), "a VM runs")
        self.assertEqual(updates.why_not(self.data, db, idle, lambda: True), "the model is busy")
        conversation(db, "user")
        self.assertEqual(updates.why_not(self.data, db, idle, idle), "someone waits for her answer")

    def test_the_daemon_hook_applies_records_and_asks_for_a_restart(self):
        from aether import daemon as daemon_module
        updates.stage(self.root, self.data, "next", "two", "OK")
        conversation(self.data / "conversation.db", "assistant")
        recorded = []
        fake = SimpleNamespace(app=SimpleNamespace(vm=None, online=None, drives=SimpleNamespace(
            record=lambda kind, data: recorded.append((kind, data)))), exit_code=0, _stop=mock.Mock())
        with mock.patch.object(daemon_module.settings, "DATA_DIR", self.data), \
                mock.patch.object(daemon_module, "_model_busy", lambda: False):
            said = daemon_module._update_hook(fake, root=self.root)()
        self.assertIn("applied", said)
        self.assertEqual(fake.exit_code, updates.RESTART)
        fake._stop.set.assert_called_once()
        self.assertEqual(recorded[0][0], "updated")
        self.assertEqual(updates.git(self.root, "rev-parse", "HEAD"), self.next)


class SleepStepTest(AppCase):
    def test_a_staged_update_is_the_last_step_of_her_sleep(self):
        drives = self.drives
        calls = []
        drives.update_hook = lambda: calls.append(1) or "waits: a VM runs"
        drives.update_data_dir = self.tmp / "data"
        drives.fall_asleep()
        self.assertNotIn("update", drives.inner["asleep"]["steps"])  # nothing staged: no step
        drives.wake()
        (self.tmp / "data" / "updates").mkdir(parents=True, exist_ok=True)
        (self.tmp / "data" / "updates" / "pending.json").write_text(json.dumps({"commit": "x"}))
        drives.fall_asleep()
        self.assertEqual(drives.inner["asleep"]["steps"][-1], "update")
        while drives.asleep():
            state = drives.inner["asleep"]
            drives.sleep_step()
        self.assertEqual(calls, [1])
        self.assertEqual(state["update"], "waits: a VM runs")
        self.assertEqual(self.app.identity.log.last("sleep")["data"]["update"], "waits: a VM runs")


if __name__ == "__main__":
    unittest.main()
