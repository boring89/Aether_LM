"""M8 VM — the controlled world as a real Linux desktop in a virtual machine.

The VM tests run only where the VM has been provisioned
(``python -m aether.vm.provision``); they boot an APFS clone of it, so the real
disk and its snapshots are never touched.
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import wait_until
from test_m2 import call
from test_m8 import WorldModel

from aether.app.application import Application
from aether.components.lm import ModelReply
from aether.components.tasks import TaskStatus
from aether.hal.devices import Frame
from aether.perception import DesktopAnalyzer
from aether.vm import VirtualMachine, VMError, clone, vm_dir

REAL = VirtualMachine(vm_dir())


class DesktopAnalyzerTest(unittest.TestCase):
    def test_text_frames_fall_back_to_the_text_analyzer(self):
        frame = Frame(kind="text", width=20, height=2, number=1, lines=("Notes - a.txt", "hello"), focus="Notes")
        scene = DesktopAnalyzer().analyze(frame)
        self.assertEqual((scene.frame, scene.app), (1, "Notes"))


class GuestPathTest(unittest.TestCase):
    def test_snapshot_names_are_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = VirtualMachine(Path(tmp))
            with self.assertRaises(VMError):
                vm.snapshot("../escape")
            with self.assertRaises(VMError):
                vm.start()  # no disk


@unittest.skipUnless(REAL.provisioned(), "the VM is not provisioned (python -m aether.vm.provision)")
class VMWorldTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = REAL.dir.parent / "vm-test"
        shutil.rmtree(cls.dir, ignore_errors=True)
        cls.dir.mkdir(parents=True)
        clone(REAL.disk, cls.dir / "disk.raw")
        shutil.copy(REAL.efi, cls.dir / "efi.vars")
        (cls.dir / "provisioned").write_text("test clone\n")
        os.environ["AETHER_VM_DIR"] = str(cls.dir)

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("AETHER_VM_DIR", None)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_operator_mission_in_the_vm(self):
        model = WorldModel(operator=[
            call("Eye__Describe"),
            call("Body__Type", text="buy milk"),
            call("Body__Press", key="Ctrl+S"),
            ModelReply("Typed buy milk into notes.txt and saved it."),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", autonomy=True, body="vm",
                              perception=False)
            app.tasks.quiet_seconds = 0
            with app:
                vm = app.vm.vm
                self.assertTrue(wait_until(lambda: app.eye.scene is not None
                                           and app.eye.scene.app == "Mousepad", 30))
                scene = app.eye.scene
                self.assertEqual(scene.title, "notes.txt")
                self.assertFalse(app.vm.status()["network"])

                task_id = app.mission("Write 'buy milk' in notes.txt and save it")
                self.assertTrue(wait_until(lambda: app.tasks.store.get(task_id).status
                                           in (TaskStatus.COMPLETED, TaskStatus.FAILED), 120))
                task = app.tasks.store.get(task_id)
                saved = vm.call("fs.read", path="notes.txt")
                snapshots = vm.snapshots()

        import base64
        self.assertEqual(task.status, TaskStatus.COMPLETED, task.result)
        self.assertEqual(base64.b64decode(saved["data"]).decode().strip(), "buy milk")
        self.assertIn(f"task-{task_id}", snapshots)  # checkpointed before acting
        tools = model.operator_tools()
        self.assertTrue({"Body__Type", "Body__Press", "Eye__Describe"} <= tools)
        self.assertFalse({t for t in tools if t.split("__")[0] in ("VM", "FileSystem", "Network", "Tasks")})


if __name__ == "__main__":
    unittest.main()
