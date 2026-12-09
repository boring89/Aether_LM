"""M29: making: Aether writes small programs about what it read and runs them in its VM's workshop."""

from __future__ import annotations

import importlib.util
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.core import AbstractComponent, Result, Schema
from aether.drives.making import FIX_PROMPT, LOOK_PROMPT, MAKE_PROMPT
from aether.security import Budgets, Risk
from test_m22 import Clock

AGENT = Path(__file__).resolve().parents[1] / "src" / "aether" / "vm" / "agent.py"

GOOD = "for n in range(1, 6):\n    print(n * n)\n"
BROKEN = "print(1 / 0)\n"


class FakeWorkshop(AbstractComponent):
    """Stands in for the VM: it runs nothing, it answers like the guest agent would."""
    name = "VM"

    def __init__(self):
        super().__init__()
        self.runs = []

    def define(self, dmz):
        dmz.capability("VM.Run", Schema.struct(name=str, code=str), "run a program", Risk.MEDIUM)

    def on_request(self, name, params):
        if name == "VM.Run":
            self.runs.append(params)
            if "1 / 0" in params["code"]:
                value = {"code": 1, "stdout": "", "stderr": "ZeroDivisionError: division by zero", "seconds": 0.1}
            else:
                value = {"code": 0, "stdout": "1\n4\n9\n16\n25\n", "stderr": "", "seconds": 0.1}
            return Result.completed(source=self.name, value=value)
        return super().on_request(name, params)


class Maker:
    def __init__(self, first=BROKEN, title="squares of the whales"):
        self.first, self.title, self.looked = first, title, []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        if system == MAKE_PROMPT:
            self.asked = messages[1]["content"]
            return ModelReply(f"TITLE: {self.title}\n```python\n{self.first}```")
        if system == FIX_PROMPT:
            self.fix_seen = messages[1]["content"]
            return ModelReply(f"```python\n{GOOD}```")
        if system.startswith(LOOK_PROMPT.split("{")[0]):
            self.looked.append(system)
            return ModelReply("NOTE: 程序打印了五个平方数，增长得越来越快。\nNEXT: 無")
        return ModelReply("ok")


class MakingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Maker()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.workshop = FakeWorkshop()
        self.app.core.register(self.workshop)
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.tick_interval = 3600
        drives.clock = self.clock
        drives.rng = random.Random(3)
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        drives.inner["readings"] = [{"time": 0, "id": 1, "title": "Square number", "part": 1,
                                     "note": "A square number is a number times itself."}]
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def away(self, minutes):
        self.clock.t += minutes * 60
        self.drives.update()
        return self.drives.regulate()

    def test_alone_it_writes_a_program_fixes_it_once_and_notes_what_it_showed(self):
        self.assertNotIn("making", self.drives.regulate())  # the user is here
        self.assertIn("making", self.away(15))
        self.assertIn("Square number", self.model.asked)
        self.assertEqual([r["name"] for r in self.workshop.runs], ["m1.py", "m1.py"])
        self.assertIn("ZeroDivisionError", self.model.fix_seen)  # it saw why it failed
        self.assertEqual(self.workshop.runs[1]["code"].strip(), GOOD.strip())
        self.assertIn("16\n25", self.model.looked[0])  # it judged from the real output
        made = self.drives.inner["makes"][-1]
        self.assertTrue(made["ok"])
        self.assertEqual(made["tries"], 2)
        self.assertEqual(made["code"].strip(), GOOD.strip())  # the fixed code is kept for `aether top`
        notes = [r.text for r in self.app.memory.store.recent(10) if r.text.startswith("我寫了")]
        self.assertEqual(len(notes), 1)
        self.assertIn("〈squares of the whales〉（因為讀了《Square number》），它跑起來了", notes[0])
        self.assertIn("程序打印了五個平方數", notes[0])  # Simplified slips are made Traditional
        self.assertNotIn("下次想試", notes[0])
        logged = self.app.identity.log.last("made")["data"]
        self.assertEqual((logged["ok"], logged["tries"], logged["file"]), (True, 2, "m1.py"))
        self.assertNotIn("making", self.away(60))  # not again within four hours

    def test_one_reading_makes_one_program_and_nothing_without_a_workshop(self):
        self.model.first = GOOD
        self.away(15)
        self.assertEqual(len(self.workshop.runs), 1)
        for _ in range(4):
            self.away(5 * 60)
        self.assertEqual(len(self.workshop.runs), 1)  # the same reading is not made again
        self.drives.inner["readings"].append({"time": 0, "id": 2, "title": "Tide", "part": 1, "note": "Tides."})
        self.drives.capabilities = lambda: []  # no VM here
        self.assertFalse(self.drives.should_make(3600))

    def test_a_reading_with_nothing_to_make_is_let_go(self):
        self.model.title = "NONE"
        self.away(15)
        self.assertEqual(self.workshop.runs, [])
        self.assertEqual(self.drives.inner["makes"][-1]["note"], "nothing to make from it")
        self.clock.t += 5 * 3600
        self.assertFalse(self.drives.should_make(3600))  # that reading is done with


class GuestRunTest(unittest.TestCase):
    """The guest agent's py.run, on the host: confined to the world, limited in time, output kept."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("guest_agent", AGENT)
        self.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agent)
        self.world = Path(tempfile.mkdtemp()).resolve()
        self.agent.WORLD = str(self.world)
        self.agent.PYTHON = sys.executable  # the guest's is /usr/bin/python3
        (self.world / "workshop").mkdir()

    def tearDown(self):
        shutil.rmtree(self.world, ignore_errors=True)

    def run_code(self, code, **kw):
        (self.world / "workshop" / "p.py").write_text(code)
        return self.agent.op_run("workshop/p.py", **kw)

    def test_runs_reports_and_stops_runaways(self):
        done = self.run_code("import os\nprint(sum(range(10)), os.getcwd().endswith('workshop'))\n")
        self.assertEqual((done["code"], done["stdout"]), (0, "45 True\n"))
        failed = self.run_code("raise SystemExit('nope')\n")
        self.assertEqual(failed["code"], 1)
        self.assertIn("nope", failed["stderr"])
        stuck = self.run_code("while True:\n    pass\n", timeout=1)
        self.assertIsNone(stuck["code"])
        self.assertIn("took too long", stuck["stderr"])

    def test_only_python_files_in_the_world(self):
        with self.assertRaises(self.agent.Fault):
            self.agent.op_run("../../etc/passwd")
        (self.world / "notes.txt").write_text("x")
        with self.assertRaises(self.agent.Fault):
            self.agent.op_run("notes.txt")


class FreshCloneTest(unittest.TestCase):
    """The workshop boots from a new clone each time and reboots when the guest's disk fails."""

    def test_each_boot_starts_from_the_provisioned_disk(self):
        from aether.vm import VirtualMachine
        from aether.vm.component import VMComponent
        from aether.vm.machine import VMError
        tmp = Path(tempfile.mkdtemp())
        try:
            golden = VirtualMachine(tmp / "vm")
            golden.dir.mkdir()
            golden.disk.write_bytes(b"clean disk")
            golden.efi.write_bytes(b"efi")
            (golden.dir / "provisioned").write_text("yes")
            work = VirtualMachine(tmp / "vm-work")
            boots = []

            def start(network=False):
                boots.append(work.disk.read_bytes())
                work.disk.write_bytes(b"damaged at run time")  # what a bad night does to it
            work.start, work.stop, work.wait_agent = start, lambda *a, **k: None, lambda *a, **k: None
            work.call = lambda op, **p: (_ for _ in ()).throw(VMError("BAD_REQUEST", "OSError: [Errno 5] "
                                                                     "Input/output error: '/usr/games/stockfish'"))
            component = VMComponent(work, open_apps=(), fresh_from=golden)
            component.push = lambda *a, **k: None  # no core here
            component._boot()
            result = component.on_request("VM.Chess", {"moves": []})
            self.assertFalse(result.ok)
            self.assertEqual(boots, [b"clean disk", b"clean disk"])  # rebooted, again from the clean disk
            self.assertEqual(golden.disk.read_bytes(), b"clean disk")
            self.assertEqual(component.restarts, 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class DiskLockTest(unittest.TestCase):
    def test_a_second_vm_waits_for_the_first_to_shut_down(self):
        import fcntl
        import subprocess
        from aether.vm import VirtualMachine
        tmp = Path(tempfile.mkdtemp())
        try:
            first = VirtualMachine(tmp)
            first._claim_disk()
            orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                      pass_fds=(first._disk_lock,))  # a host left behind by a killed parent
            (tmp / "vm.pid").write_text(str(orphan.pid))
            first._release_disk()  # the parent is gone; only the orphan holds the lock
            second = VirtualMachine(tmp)
            second._claim_disk(wait=10)  # asks the orphan to stop, then takes the disk
            self.assertIsNotNone(orphan.wait(5))
            with self.assertRaises(BlockingIOError):
                fd = os.open(tmp / "vm.lock", os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)
            second._release_disk()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
