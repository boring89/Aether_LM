"""M15 Self-maintenance: supervision with backoff and quarantine, hang and error-storm detection,
state snapshots, integrity checks and boot-time repair."""

import json
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from helpers import wait_until

from aether.core import AbstractComponent, AetherCore, LifecycleState
from aether.core.supervisor import RestartPolicy, Supervisor
from aether.maintenance import StateKeeper, check_file
from aether.security import Operation, Policy, Risk, SecurityCore


def everything():
    return Policy().allow("*", Operation.EXEC, "*").allow("*", Operation.READ, "*")


class Probe(AbstractComponent):
    name = "Probe"


class SupervisorTest(unittest.TestCase):

    def test_backoff_budget_and_stability(self):
        now = [0.0]
        sup = Supervisor(RestartPolicy(base=1.0, max_restarts=3, window=100, stable=50), clock=lambda: now[0])
        self.assertEqual(sup.decide("A", "x"), "restart")      # attempt 1, immediately
        now[0] = 0.5
        self.assertEqual(sup.decide("A", "x"), "wait")         # attempt 2 waits 1 s
        now[0] = 1.1
        self.assertEqual(sup.decide("A", "x"), "restart")
        now[0] = 2.0
        self.assertEqual(sup.decide("A", "x"), "wait")         # attempt 3 waits 2 s
        now[0] = 3.2
        self.assertEqual(sup.decide("A", "x"), "restart")
        now[0] = 10
        self.assertEqual(sup.decide("A", "x"), "quarantine")   # over budget
        self.assertIn("A", sup.quarantined)
        sup.release("A")
        self.assertEqual(sup.decide("A", "x"), "restart")
        sup.healthy("A")
        now[0] = 70
        sup.healthy("A")                                       # stable for 60 s: budget earned back
        self.assertEqual(sup.attempts("A"), 0)


class Slow(AbstractComponent):
    name = "Slow"
    hang_timeout = 0.3
    gate = threading.Event()

    def define(self, dmz):
        dmz.capability("Slow.Hang", None, "", Risk.LOW)
        dmz.capability("Slow.Ping", None, "", Risk.LOW)
        dmz.capability("Slow.Fail", None, "", Risk.LOW)

    def on_request(self, name, params):
        if name == "Slow.Hang":
            type(self).gate.wait(10)
            return None
        if name == "Slow.Fail":
            raise RuntimeError("bug")
        return None


class FailureDetectionTest(unittest.TestCase):

    def setUp(self):
        Slow.gate = threading.Event()
        self.core = AetherCore(SecurityCore(everything()), health_interval=0.05,
                               restart_policy=RestartPolicy(base=0.05, max_restarts=3))
        self.slow, self.probe = Slow(), Probe()
        self.core.register(self.slow)
        self.core.register(self.probe)
        self.core.start()

    def tearDown(self):
        Slow.gate.set()
        self.core.stop()

    def test_a_stuck_component_is_restarted_and_its_request_fails(self):
        hung = self.probe.request("Slow.Hang")
        result = hung.wait(5)
        self.assertFalse(result.ok)
        self.assertIn("restarted", result.message)
        self.assertTrue(wait_until(lambda: self.slow.state is LifecycleState.RUNNING))
        self.assertTrue(self.probe.request("Slow.Ping").wait(2).ok)  # serves again while the old thread is stuck
        Slow.gate.set()
        time.sleep(0.2)
        self.assertTrue(self.probe.request("Slow.Ping").wait(2).ok)  # the abandoned thread did not take over
        restarts = [h for h in self.core.supervisor.history if h["action"] == "restart"]
        self.assertTrue(restarts[0]["reason"].startswith("stuck in"))

    def test_an_error_storm_restarts_the_component(self):
        for _ in range(Slow.error_storm):
            self.probe.request("Slow.Fail").wait(1)
        self.assertTrue(wait_until(lambda: any(h["action"] == "restart" for h in self.core.supervisor.history)))
        self.assertIn("errors in", self.core.supervisor.history[0]["reason"])
        self.assertTrue(wait_until(lambda: self.slow.health().healthy))

    def test_a_dead_thread_is_restarted(self):
        class Die(BaseException):
            pass

        def die(*_):
            raise Die()
        original = self.slow.on_request
        self.slow.on_request = die
        self.probe.request("Slow.Ping")
        self.assertTrue(wait_until(lambda: any(h["action"] == "restart" for h in self.core.supervisor.history)))
        self.slow.on_request = original
        self.assertTrue(wait_until(lambda: self.probe.request("Slow.Ping").wait(1).ok))


class StateKeeperTest(unittest.TestCase):

    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        conn = sqlite3.connect(self.data / "memory.db")
        conn.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY, text TEXT)")
        conn.executemany("INSERT INTO memories (text) VALUES (?)", [(f"memory {i} " * 40,) for i in range(300)])
        conn.commit()
        conn.close()
        (self.data / "mind").mkdir()
        (self.data / "mind" / "value.json").write_text(json.dumps({"heads": {"expert": [1, 2, 3]}}))
        (self.data / "identity").mkdir()
        (self.data / "identity" / "lifelog.jsonl").write_text('{"seq": 0}\n')
        self.keeper = StateKeeper(self.data, keep=2, min_free_mb=0)

    def tearDown(self):
        shutil.rmtree(self.data, ignore_errors=True)

    def corrupt_db(self):
        path = self.data / "memory.db"
        raw = bytearray(path.read_bytes())
        raw[len(raw) // 2: len(raw) // 2 + 4096] = b"\xff" * 4096
        raw[100:120] = b"\x00" * 20
        path.write_bytes(bytes(raw))

    def test_snapshot_check_and_repair(self):
        snap = self.keeper.snapshot("test")
        self.assertEqual(snap["files"], 3)
        self.assertTrue(self.keeper.check()["ok"])
        self.corrupt_db()
        (self.data / "mind" / "value.json").write_text('{"heads": {"expe')  # cut short by a crash
        report = self.keeper.check()
        self.assertFalse(report["ok"])
        self.assertEqual(sorted(report["problems"]), ["memory.db", "mind/value.json"])

        boot = self.keeper.preflight()
        self.assertEqual(sorted(r["file"] for r in boot["repaired"]), ["memory.db", "mind/value.json"])
        self.assertTrue(self.keeper.check()["ok"])
        conn = sqlite3.connect(self.data / "memory.db")
        self.assertEqual(conn.execute("SELECT count(*) FROM memories").fetchone()[0], 300)
        conn.close()
        self.assertTrue(any((self.data / "quarantine").rglob("memory.db")))  # the damaged copy is kept

    def test_no_good_copy_starts_fresh(self):
        (self.data / "mind" / "value.json").write_text("{broken")
        boot = self.keeper.preflight()
        self.assertEqual([l["file"] for l in boot["lost"]], ["mind/value.json"])
        self.assertFalse((self.data / "mind" / "value.json").exists())

    def test_a_damaged_snapshot_is_skipped(self):
        first = self.keeper.snapshot()
        time.sleep(1.1)
        second = self.keeper.snapshot()
        (self.keeper.root / second["name"] / "mind" / "value.json").write_text("{bad")
        (self.data / "mind" / "value.json").write_text("{worse")
        boot = self.keeper.preflight()
        self.assertEqual(boot["repaired"][0]["from"], first["name"])

    def test_staged_rollback_keeps_history(self):
        snap = self.keeper.snapshot()
        (self.data / "mind" / "value.json").write_text(json.dumps({"heads": {"expert": [9]}}))
        (self.data / "identity" / "lifelog.jsonl").write_text('{"seq": 0}\n{"seq": 1}\n')
        self.keeper.stage_restore(snap["name"])
        boot = self.keeper.preflight()
        self.assertEqual(boot["rolled_back_to"], snap["name"])
        self.assertEqual(json.loads((self.data / "mind" / "value.json").read_text())["heads"]["expert"], [1, 2, 3])
        self.assertEqual(len((self.data / "identity" / "lifelog.jsonl").read_text().splitlines()), 2)
        self.assertFalse((self.data / "restore.json").exists())

    def test_keep_prunes_old_snapshots(self):
        for _ in range(3):
            self.keeper.snapshot()
        self.assertEqual(len(self.keeper.snapshots()), 2)

    def test_check_file_kinds(self):
        bad = self.data / "x.db"
        bad.write_bytes(b"not sqlite at all")
        self.assertIn("SQLite", check_file(bad))
        self.assertEqual(check_file(self.data / "memory.db"), "")


class ApplicationRepairTest(unittest.TestCase):

    def test_memories_survive_a_damaged_database(self):
        from aether.app.application import Application
        from aether.components.lm.base import ModelReply

        class Model:
            def chat(self, messages, tools=None):
                return ModelReply(content="ok")

        data = Path(tempfile.mkdtemp())
        (data / "ws").mkdir()
        kw = dict(workspace=data / "ws", data_dir=data, vectors=False, perception=False, body=None,
                  identity=False, mind=False)
        try:
            app = Application(Model(), **kw)
            for i in range(200):
                app.memory.store.store(f"fact number {i}: " + "detail " * 30, kind="fact")
            app.start()
            self.assertTrue(app.ui.request("Maintenance.Snapshot", {"label": "t"}).wait(10).ok)
            app.stop()
            app.memory.store.close()
            path = data / "memory.db"
            raw = bytearray(path.read_bytes())
            raw[:100] = b"\x00" * 100
            path.write_bytes(bytes(raw))

            again = Application(Model(), **kw)
            self.assertEqual([r["file"] for r in again.boot["repaired"]], ["memory.db"])
            self.assertEqual(again.memory.store.stats()["total"], 200)
            again.memory.store.close()
        finally:
            shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
