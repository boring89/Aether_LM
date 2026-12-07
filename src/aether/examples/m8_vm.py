"""M8 VM demo: Aether works on its own in a real Linux desktop inside a virtual machine.

Needs llama-server on AETHER_MODEL_URL and a provisioned VM
(``python -m aether.vm.provision``). The demo boots an APFS clone of the VM,
so the real disk is never changed. The VM has no network device. Its editor
shows notes.txt. The Operator gets a mission, sees the screen only through
the Eye (OCR of pixels), and acts only through verified Body actions. The VM
is checkpointed before the Operator acts.

    PYTHONPATH=src .venv/bin/python -m aether.examples.m8_vm
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from aether.app.application import Application
from aether.components.tasks import TaskStatus
from aether.infrastructure.logging import configure
from aether.vm import VirtualMachine, clone, vm_dir

MISSION = ("In the text editor that is open, write a shopping list with three items: milk, eggs and bread, "
           "one per line. Then save the file.")


def main() -> int:
    configure(logging.ERROR)
    real = VirtualMachine(vm_dir())
    if not real.provisioned():
        print("the VM is not provisioned: PYTHONPATH=src .venv/bin/python -m aether.vm.provision")
        return 1
    demo = real.dir.parent / "vm-demo"
    shutil.rmtree(demo, ignore_errors=True)
    demo.mkdir()
    clone(real.disk, demo / "disk.raw")
    shutil.copy(real.efi, demo / "efi.vars")
    (demo / "provisioned").write_text("demo clone\n")
    os.environ["AETHER_VM_DIR"] = str(demo)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            app = Application(workspace=Path(tmp) / "ws", data_dir=Path(tmp) / "data", autonomy=True, body="vm",
                              perception=False, operator_rounds=16, task_timeout=600)
            with app:
                print(f"VM up in {time.monotonic() - started:.0f}s: {app.vm.status()}")
                while app.eye.scene is None or app.eye.scene.app != "Mousepad":
                    time.sleep(0.2)
                print(f"the Eye sees: {app.eye.scene.app} / {app.eye.scene.title}")
                print(f"mission: {MISSION}")
                task_id = app.mission(MISSION)
                deadline = time.monotonic() + 600
                while time.monotonic() < deadline and app.tasks.store.get(task_id).status in (
                        TaskStatus.QUEUED, TaskStatus.RUNNING):
                    time.sleep(0.5)
                task = app.tasks.store.get(task_id)
                print(f"\n#{task.id} {task.status} after {time.monotonic() - started:.0f}s: {task.result[:500]}")
                vm = app.vm.vm
                text = base64.b64decode(vm.call("fs.read", path="notes.txt")["data"]).decode()
                print(f"checkpoints: {vm.snapshots()}")
                print(f"notes.txt on the VM's disk: {text!r}")
                Path(tmp, "screen.png").write_bytes(app.driver.capture().image)
                shutil.copy(Path(tmp, "screen.png"), demo.parent / "vm-demo.png")
        ok = all(item in text.lower() for item in ("milk", "eggs", "bread"))
        print("\nresult: " + ("the list is saved in the VM" if ok else "the list is NOT on disk"))
        return 0 if ok else 2
    finally:
        os.environ.pop("AETHER_VM_DIR", None)
        shutil.rmtree(demo, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
