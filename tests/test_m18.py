"""M18 Long-term autonomy: bounded memory, log rotation, upkeep, leak trends, the daemon."""

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from aether.components.filesystem import Journal
from aether.components.memory import ConversationMemory, ConversationStorage
from aether.security import AuditLog


class BoundsTest(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_conversation_ram_is_bounded_and_disk_keeps_everything(self):
        storage = ConversationStorage(self.dir / "c.db")
        memory = ConversationMemory(storage, max_messages=10)
        for i in range(1000):
            memory.add_user(f"message {i}")
        self.assertLessEqual(len(memory.messages), 2 * memory.keep + 1)
        self.assertEqual(memory.messages[0]["role"], "system")
        self.assertEqual(memory.get_messages()[-1]["content"], "message 999")
        self.assertEqual(storage.count(), 1001)
        again = ConversationMemory(ConversationStorage(self.dir / "c.db"), max_messages=10)
        self.assertEqual(len(again.messages), again.keep + 1)  # system + recent, not the whole life
        self.assertEqual(again.messages[0]["role"], "system")
        self.assertEqual(again.messages[-1]["content"], "message 999")

    def test_audit_rotation_keeps_the_chain(self):
        log = AuditLog(self.dir / "audit.jsonl", max_bytes=3000)
        for i in range(200):
            log.record("event", i=i, pad="x" * 40)
        self.assertGreater(len(list(self.dir.glob("audit.*.jsonl.gz"))), 3)
        self.assertEqual(log.verify(), (True, "200 entries intact"))
        self.assertEqual([e["i"] for e in log.entries(3)], [197, 198, 199])
        resumed = AuditLog(self.dir / "audit.jsonl", max_bytes=3000)
        resumed.record("later")
        self.assertTrue(resumed.verify()[0])
        segment = sorted(self.dir.glob("audit.*.jsonl.gz"))[0]
        import gzip
        lines = gzip.open(segment, "rt").read().splitlines()
        lines[1] = lines[1].replace('"i": 1', '"i": 9')
        with gzip.open(segment, "wt") as fh:
            fh.write("\n".join(lines) + "\n")
        self.assertFalse(resumed.verify()[0])  # tampering in an old segment is still found

    def test_journal_prune(self):
        journal = Journal(self.dir / "journal")
        for i in range(50):
            journal.record("write", f"f{i}.txt", b"old")
        self.assertEqual(journal.prune(max_entries=10), 40)
        self.assertEqual(len(journal.recent(100)), 10)
        self.assertEqual(len(list((self.dir / "journal" / "blobs").iterdir())), 10)
        self.assertEqual(journal.record("write", "g.txt", b"x").id, 51)  # ids never repeat
        reloaded = Journal(self.dir / "journal")
        self.assertEqual(len(reloaded.recent(100)), 11)


class LeakTrendTest(unittest.TestCase):

    def test_growth_is_noticed_and_flat_is_not(self):
        from aether.maintenance import Maintenance, StateKeeper
        now = [0.0]
        m = Maintenance(StateKeeper(Path(tempfile.mkdtemp())), clock=lambda: now[0])
        for hour in range(12):
            now[0] = hour * 3600
            m.samples.append({"t": now[0], "rss_mb": 400 + 40 * hour, "threads": 30, "fds": 50})
        self.assertAlmostEqual(m.trend("rss_mb"), 40.0, places=3)
        leaks = m.leaks()
        self.assertEqual(len(leaks), 1)
        self.assertIn("rss_mb", leaks[0])

    def test_a_few_hours_after_a_restart_are_too_few_to_call_a_leak(self):
        """12-28: 4 h after a restart a plateau after an arcade game read as a leak and unsettled her."""
        from aether.maintenance import Maintenance, StateKeeper
        now = [0.0]
        m = Maintenance(StateKeeper(Path(tempfile.mkdtemp())), clock=lambda: now[0])
        for step in range(24):  # 4 h, one sample every 10 min
            now[0] = step * 600
            m.samples.append({"t": now[0], "rss_mb": 220 + 5 * step, "threads": 30, "fds": 50})
        self.assertEqual(m.leaks(), [])

    def test_upkeep_runs_and_reports_failures(self):
        from aether.maintenance import Maintenance, StateKeeper
        m = Maintenance(StateKeeper(Path(tempfile.mkdtemp())),
                        upkeep={"ok": lambda: 3, "bad": lambda: 1 / 0})
        m.push = lambda *a: None
        done = m.do_upkeep()
        self.assertEqual(done["ok"], 3)
        self.assertIn("failed", done["bad"])


    def test_a_model_stopped_on_purpose_is_not_a_problem(self):
        """12-11: stepping aside for the user's GPU counted as "the model server does not answer", twice."""
        from types import SimpleNamespace
        from aether.daemon import _away
        from aether.maintenance import Maintenance, StateKeeper
        m = Maintenance(StateKeeper(Path(tempfile.mkdtemp())), model_url="http://127.0.0.1:9/v1/chat")
        pushed = []
        m.push = lambda name, value: pushed.append(value.get("kind"))
        self.assertFalse(m._model_ok())  # nothing listens there: a fault
        app = SimpleNamespace(drives=SimpleNamespace(held=None), maintenance=m)
        _away(app, "the computer is busy (GPU 83%)")
        self.assertEqual(app.drives.held, "the computer is busy (GPU 83%)")
        m.check()
        self.assertNotIn("model", pushed)
        _away(app, None)
        self.assertIsNone(app.drives.held)
        m.check()
        self.assertIn("model", pushed)

    def test_damage_found_says_what_in_the_log(self):
        """12-19: damage was found every 10 minutes for an hour and nothing said which file, or what was wrong."""
        from aether.maintenance import Maintenance, StateKeeper
        data = Path(tempfile.mkdtemp())
        (data / "mind").mkdir()
        (data / "mind" / "drives.json").write_text("{not json")
        m = Maintenance(StateKeeper(data))
        m.push = lambda name, value: None
        m.snapshot = lambda label="scheduled": {}
        with self.assertLogs("aether", "WARNING") as logs:
            m.check()
        self.assertTrue(any("damage found in mind/drives.json" in line for line in logs.output))


class DaemonTest(unittest.TestCase):

    def test_socket_control(self):
        from aether.app.application import Application
        from aether.components.lm.base import ModelReply
        from aether.daemon import Daemon, call

        class Model:
            def chat(self, messages, tools=None):
                return ModelReply("pong")

        root = Path(tempfile.mkdtemp(prefix="ad"))
        (root / "ws").mkdir()
        app = Application(Model(), workspace=root / "ws", data_dir=":memory:", perception=False, body=None,
                          mind=False)
        sock = root / "s.sock"
        daemon = Daemon(app, sock)
        app.start()
        server = threading.Thread(target=daemon.serve, daemon=True)
        server.start()
        try:
            for _ in range(50):
                if sock.exists():
                    break
                time.sleep(0.05)
            self.assertEqual(oct(sock.stat().st_mode & 0o777), "0o600")
            self.assertTrue(call({"op": "say", "text": "ping"}, sock)["accepted"])
            for _ in range(50):
                messages = call({"op": "inbox"}, sock)["messages"]
                if messages:
                    break
                time.sleep(0.1)
            self.assertEqual(messages[0]["text"], "pong")
            status = call({"op": "status"}, sock)
            self.assertTrue(status["healthy"]["AetherLM"])
            self.assertEqual(call({"op": "stop"}, sock), {"stopping": True})
            server.join(5)
            self.assertFalse(sock.exists())
        finally:
            daemon.stop()
            app.stop()
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
