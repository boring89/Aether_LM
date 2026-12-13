"""12-13 (step 8 on the G16): the guest writes its page cache to disk before every snapshot."""

from __future__ import annotations

import base64
import unittest

from aether.vm.component import VMComponent
from aether.vm.machine import VMError


class VM:
    def __init__(self, knows_sync=True, fail=None):
        self.knows_sync, self.fail = knows_sync, fail
        self.events: list[tuple] = []
        self.running, self.cpus, self.memory_mb = True, 2, 768

    def provisioned(self):
        return True

    def alive(self):
        return self.running

    def start(self, network=False):
        self.running = True

    def wait_agent(self, timeout):
        return {}

    def stop(self):
        self.running = False

    def call(self, op, **params):
        self.events.append(("call", op, params))
        if op == "fs.sync":
            if self.fail:
                raise VMError(self.fail, "the agent did not answer")
            if not self.knows_sync:
                raise VMError("UNKNOWN_OP", "unknown op 'fs.sync'")
        return {"code": 0, "stdout": "", "stderr": ""}

    def snapshot(self, name):
        self.events.append(("snapshot", name))

    def snapshots(self):
        return [e[1] for e in self.events if e[0] == "snapshot"]

    def drop_snapshot(self, name):
        pass


class SnapshotSyncTest(unittest.TestCase):
    def make(self, vm):
        component = VMComponent(vm, open_apps=(), on_demand=True, idle_stop_after=600)
        component.push = lambda *a, **k: None
        component.on_initialize()
        return component

    def test_the_guest_syncs_before_a_snapshot(self):
        vm = VM()
        self.assertTrue(self.make(vm).on_request("VM.Snapshot", {"name": "before-edit"}).ok)
        ops = [e[1] for e in vm.events]
        self.assertLess(ops.index("fs.sync"), ops.index("before-edit"))

    def test_and_before_a_checkpoint(self):
        vm = VM()
        self.make(vm)._checkpoint(7)
        ops = [e[1] for e in vm.events]
        self.assertLess(ops.index("fs.sync"), ops.index("task-7"))

    def test_an_older_image_syncs_with_a_small_program(self):
        vm = VM(knows_sync=False)
        self.assertTrue(self.make(vm).on_request("VM.Snapshot", {"name": "s1"}).ok)
        calls = [e for e in vm.events if e[0] == "call"]
        self.assertEqual([c[1] for c in calls], ["fs.sync", "fs.write", "py.run"])
        self.assertEqual(base64.b64decode(calls[1][2]["data"]), b"import os\nos.sync()\n")
        self.assertEqual(calls[1][2]["path"], calls[2][2]["path"])
        self.assertEqual(vm.events[-1], ("snapshot", "s1"))

    def test_a_failed_sync_still_takes_the_snapshot(self):
        vm = VM(fail="AGENT_UNAVAILABLE")
        self.assertTrue(self.make(vm).on_request("VM.Snapshot", {"name": "s2"}).ok)
        self.assertEqual(vm.events[-1], ("snapshot", "s2"))
        self.assertNotIn("py.run", [e[1] for e in vm.events])

    def test_the_agent_has_the_op(self):
        from aether.vm import agent
        self.assertIn("fs.sync", agent.OPS)


if __name__ == "__main__":
    unittest.main()
