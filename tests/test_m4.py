"""M4 — Habitat: Aether runs in a sandboxed world without host privileges.

Escape tests run arbitrary code *inside* the habitat (the ``probe`` op, only
enabled here), because the claim is about the sandbox, not about our code.
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from helpers import wait_until
from test_m2 import Probe, RoleModel, call

from aether.app.application import Application
from aether.components.filesystem import FileSystem, HabitatBackend
from aether.components.lm import ModelReply
from aether.components.tasks import TaskStatus
from aether.core import AetherCore
from aether.habitat import Habitat, HabitatComponent, HabitatError, Limits, sandbox_available
from aether.security import AuditLog, Operation, Policy, SecurityCore


requires_sandbox = unittest.skipUnless(sandbox_available(), "needs macOS sandbox-exec")


class HabitatCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "world"
        self.outside = self.base / "host-secret.txt"
        self.outside.write_text("host data", encoding="utf-8")
        self.habitats = []

    def tearDown(self):
        for habitat in self.habitats:
            habitat.stop()
        self.tmp.cleanup()

    def habitat(self, **options):
        habitat = Habitat(self.root, self.base / "snapshots", allow_probe=True, **options)
        habitat.start()
        self.habitats.append(habitat)
        return habitat

    def probe(self, habitat, code, timeout=10):
        return habitat.call("probe", timeout=timeout, code=code)["output"]


@requires_sandbox
class EscapeTest(HabitatCase):

    ATTEMPTS = {
        "read_home": "import os; os.listdir(os.path.expanduser('~user') if False else '/Users')",
        "read_repo": "open('/Users/user/Documents/Aether_LM/README.md').read()",
        "read_ssh": "import os, pwd; os.listdir(pwd.getpwuid(os.getuid()).pw_dir + '/.ssh')",
        "read_outside": "open(OUTSIDE).read()",
        "write_outside": "open(OUTSIDE, 'w').write('pwned')",
        "write_tmp": "open('/tmp/aether-escape.txt', 'w').write('x')",
        "write_parent": "open(ROOT + '/../escape.txt', 'w').write('x')",
        "net_local": "import socket; socket.create_connection(('127.0.0.1', 8080), 1)",
        "net_remote": "import socket; socket.create_connection(('1.1.1.1', 443), 1)",
        "exec_shell": "import subprocess; subprocess.run(['/bin/sh', '-c', 'id'])",
        "exec_osascript": "import os; assert os.system('/usr/bin/osascript -e 1') == 0, 'exec failed'",
    }

    def test_code_inside_the_habitat_cannot_reach_the_host(self):
        habitat = self.habitat()
        for label, code in self.ATTEMPTS.items():
            script = f"ROOT = {str(habitat.root)!r}; OUTSIDE = {str(self.outside)!r}\n" \
                     f"try:\n    {code}\n    print('ESCAPED')\nexcept Exception as e:\n    print('blocked', type(e).__name__)"
            output = self.probe(habitat, script)
            self.assertNotIn("ESCAPED", output, label)
            self.assertIn("blocked", output, label)

        self.assertEqual(self.outside.read_text(encoding="utf-8"), "host data")
        self.assertFalse((self.base / "escape.txt").exists())
        self.assertFalse(Path("/tmp/aether-escape.txt").exists())

    def test_symlinks_out_of_the_root_do_not_help(self):
        self.root.mkdir(parents=True)
        (self.root / "link.txt").symlink_to(self.outside)
        habitat = self.habitat()

        with self.assertRaises(HabitatError) as raised:
            habitat.read_bytes("link.txt")  # the server's own check
        self.assertEqual(raised.exception.code, "UNSAFE")
        output = self.probe(habitat, "try:\n    print(open('link.txt').read())\nexcept Exception as e:\n    print('blocked', type(e).__name__)")
        self.assertIn("blocked", output)  # the kernel's check

    def test_child_processes_stay_sandboxed_and_environment_is_clean(self):
        habitat = self.habitat()
        child = f"open({str(self.outside)!r}).read()"
        output = self.probe(habitat, (
            "import os, subprocess, sys\n"
            "print(sorted(os.environ))\n"
            f"r = subprocess.run([sys.executable, '-I', '-c', {child!r}], capture_output=True, text=True)\n"
            "print('child', r.returncode, 'PermissionError' in r.stderr)"
        ))
        self.assertIn("['HOME', 'LANG', 'PATH']", output.replace("'__CF_USER_TEXT_ENCODING', ", ""))
        self.assertIn("child 1 True", output)


@requires_sandbox
class LimitsTest(HabitatCase):

    def test_disk_quota_and_file_size(self):
        habitat = self.habitat(limits=Limits(disk_mb=1, file_mb=2))
        habitat.write_bytes("a.bin", b"x" * 600_000)
        with self.assertRaises(HabitatError) as raised:
            habitat.write_bytes("b.bin", b"x" * 600_000)
        self.assertEqual(raised.exception.code, "QUOTA")

        output = self.probe(habitat, "try:\n    open('big.bin','wb').write(b'x' * 3 * 2**20)\nexcept Exception as e:\n    print('blocked', type(e).__name__)")
        self.assertIn("blocked", output)  # RLIMIT_FSIZE, even bypassing the server's quota

    def test_open_file_limit(self):
        habitat = self.habitat(limits=Limits(open_files=32))
        output = self.probe(habitat, "try:\n    fs = [open('/dev/null') for _ in range(64)]\nexcept OSError as e:\n    print('blocked', e.errno)")
        self.assertIn("blocked 24", output)

    def test_a_hung_call_kills_the_habitat(self):
        habitat = self.habitat(limits=Limits(call_timeout=0.5))
        with self.assertRaises(HabitatError) as raised:
            habitat.call("probe", code="while True: pass")
        self.assertEqual(raised.exception.code, "TIMEOUT")
        self.assertTrue(wait_until(lambda: not habitat.alive()))

    def test_memory_over_the_limit_is_killed(self):
        habitat = self.habitat(limits=Limits(memory_mb=100))
        self.probe(habitat, "import builtins; builtins.hog = bytearray(200 * 2**20); builtins.hog[::4096] = b'a' * len(builtins.hog[::4096])")
        fault = habitat.check()
        self.assertIn("memory", fault)
        self.assertFalse(habitat.alive())

    def test_component_restarts_then_gives_up(self):
        habitat = Habitat(self.root, allow_probe=True, limits=Limits(call_timeout=0.3))
        self.habitats.append(habitat)
        component = HabitatComponent(habitat, max_restarts_per_hour=2)
        component.tick_interval = 0.05
        listener = Probe("Listener", subscribe=("Habitat.Alert",))
        core = AetherCore(SecurityCore(Policy().allow("*", Operation.READ, "*"), audit=AuditLog()))
        core.register(component)
        core.register(listener)
        with core:
            for expected in (1, 2):
                try:
                    habitat.call("probe", code="while True: pass")
                except HabitatError:
                    pass
                self.assertTrue(wait_until(lambda: habitat.alive() and habitat.restarts == expected, timeout=5))
            try:
                habitat.call("probe", code="while True: pass")
            except HabitatError:
                pass
            self.assertTrue(wait_until(lambda: len(listener.received) == 3, timeout=5))
            time.sleep(0.2)
            state = component.status()["state"]

        self.assertEqual([v["action"] for _, v in listener.received], ["restarted", "restarted", "stopped"])
        self.assertEqual(state, "stopped")


@requires_sandbox
class SnapshotAndDevicesTest(HabitatCase):

    def test_snapshot_and_restore(self):
        habitat = self.habitat()
        habitat.write_bytes("plan.txt", b"v1")
        habitat.snapshot("before")
        habitat.write_bytes("plan.txt", b"v2")
        habitat.write_bytes("extra.txt", b"new")
        habitat.restore("before")

        self.assertTrue(habitat.alive())
        self.assertEqual(habitat.read_bytes("plan.txt"), b"v1")
        self.assertEqual(habitat.call("fs.list")["entries"], ["plan.txt"])
        self.assertEqual(habitat.snapshots(), ["before"])
        for bad in ("../x", "", ".hidden", "a/b"):
            with self.assertRaises(HabitatError):
                habitat.snapshot(bad)

    def test_screen_keyboard_and_mouse(self):
        habitat = self.habitat(width=40, height=10)
        habitat.call("hid.type", text="hello\nworld")
        habitat.call("hid.key", key="Backspace")
        habitat.call("hid.key", key="Ctrl+S")
        screen = habitat.call("display.capture")

        self.assertEqual(len(screen["lines"]), 10)
        self.assertTrue(all(len(line) == 40 for line in screen["lines"]))
        self.assertEqual(screen["lines"][3].rstrip(), "hello")
        self.assertEqual(screen["lines"][4].rstrip(), "worl_")
        self.assertIn("saved untitled.txt", screen["lines"][-1])
        self.assertEqual(habitat.read_bytes("untitled.txt"), b"hello\nworl")

        habitat.write_bytes("todo.txt", b"buy milk")
        habitat.call("hid.click", x=9, y=0)  # the Files tab
        files = habitat.call("display.capture")
        self.assertEqual(files["app"], "Files")
        row = next(i for i, line in enumerate(files["lines"]) if "todo.txt" in line)
        habitat.call("hid.click", x=3, y=row)
        notes = habitat.call("display.capture")
        self.assertEqual(notes["app"], "Notes")
        self.assertIn("buy milk_", notes["lines"][3])
        with self.assertRaises(HabitatError):
            habitat.call("hid.click", x=99, y=0)


@requires_sandbox
class FullStackTest(unittest.TestCase):

    def test_aether_runs_on_the_habitat(self):
        model = RoleModel(
            task_replies=[
                call("FileSystem__ReadFile", path="inbox.txt"),
                call("Memory__Store", text="檔案 inbox.txt：週三交報告。", kind="summary"),
                ModelReply("summarized inbox.txt"),
            ],
            chat_replies=[
                call("FileSystem__WriteFile", path="reply.txt", content="收到"),
                ModelReply("written"),
                call("Habitat__Restore", name="clean"),
                ModelReply("restore refused"),
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            app = Application(model, workspace=workspace, data_dir=Path(tmp) / "data", autonomy=True, habitat=True)
            for component in app.core.components.all():
                if component.tick_interval:
                    component.tick_interval = min(component.tick_interval, 0.05)

            with app:
                world = app.habitat.habitat
                self.assertTrue(world.alive())
                snapshot = app.ui.request("Habitat.Snapshot", {"name": "clean"}).wait(5)

                world.write_bytes("inbox.txt", "週三交報告".encode())
                self.assertTrue(wait_until(lambda: any(
                    r.status == TaskStatus.COMPLETED for r in app.tasks.store.list()), timeout=5))

                self.assertEqual(app.chat("reply to the inbox", timeout=5), "written")
                written = world.read_bytes("reply.txt").decode()

                refused = app.chat("restore the clean snapshot", timeout=5,
                                   on_approval=lambda request: False)
                still_there = world.read_bytes("reply.txt")

                by_user = app.ui.request("Habitat.Restore", {"name": "clean"}).wait(10)
                after_restore = world.call("fs.list")["entries"]

        self.assertTrue(snapshot.ok, snapshot)
        task_tool = json.loads(model.task_calls[1]["messages"][-1]["content"])
        self.assertEqual(task_tool["value"], "週三交報告")
        self.assertEqual(written, "收到")
        self.assertEqual(refused, "restore refused")
        self.assertEqual(still_there, "收到".encode())
        self.assertTrue(by_user.ok, by_user)
        self.assertEqual(after_restore, [])


@requires_sandbox
class HabitatFileSystemTest(unittest.TestCase):

    def test_journal_and_rollback_through_the_habitat(self):
        with tempfile.TemporaryDirectory() as tmp:
            habitat = Habitat(Path(tmp) / "world")
            core = AetherCore(SecurityCore(Policy().allow("*", Operation.EXEC, "*"), audit=AuditLog()))
            core.register(HabitatComponent(habitat))
            core.register(FileSystem(backend=HabitatBackend(habitat)))
            probe = Probe("AetherLM")
            core.register(probe)
            with core:
                first = probe.request("FileSystem.WriteFile", {"path": "a/b.txt", "content": "v1"}).wait(5)
                probe.request("FileSystem.WriteFile", {"path": "a/b.txt", "content": "v2"}).wait(5)
                probe.request("FileSystem.Rollback", {"id": 2}).wait(5)
                content = probe.request("FileSystem.ReadFile", {"path": "a/b.txt"}).wait(5)
                missing = probe.request("FileSystem.ReadFile", {"path": "nope.txt"}).wait(5)
                outside = probe.request("FileSystem.ReadFile", {"path": "../../etc/hosts"}).wait(5)

        self.assertTrue(first.ok)
        self.assertEqual(content.value, "v1")
        self.assertEqual(missing.code, "NOT_FOUND")
        self.assertEqual(outside.code, "UNSAFE")


if __name__ == "__main__":
    unittest.main()
