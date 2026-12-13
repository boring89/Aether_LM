"""12-13: the workshop VM on the G16 (docs/vm-g16-plan.md), from the Mac's side, with no G16 and no ssh.

A FakeTransport stands in for ssh and aether-vmctl; its bridge is one end of a socketpair whose other end is
served by the real guest agent's ``serve`` (agent.py), so ``call`` is tested over the same JSON lines.
"""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import socket
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aether.core.component.dmz import DMZ
from aether.security import Risk
from aether.vm.backend import VMBackend
from aether.vm.component import VMComponent
from aether.vm.machine import VirtualMachine, VMError
from aether.vm import remote as remote_module, vmctl
from aether.vm.remote import (SSH_OPTIONS, Channel, RemoteVirtualMachine, SelectingVM, SSHTransport, parse_reply)

AGENT = Path(__file__).resolve().parents[1] / "src" / "aether" / "vm" / "agent.py"
G16 = "aethervm@192.168.0.249"


def load_agent():
    spec = importlib.util.spec_from_file_location("guest_agent_remote", AGENT)
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


class FakeTransport:
    """aether-vmctl on a G16 that can be switched off: the contract's verbs, a bridge to a real agent."""

    def __init__(self, agent, host_id="g16/x86_64"):
        self.target, self.agent, self.host_id = G16, agent, host_id
        self.up, self.fail_start, self.answer = True, False, True
        self.running: dict[str, bool] = {}
        self.snaps: dict[str, str] = {}  # name -> the host it was made on
        self.calls: list[tuple] = []
        self.bridges: list[socket.socket] = []

    def run(self, verb, *args, timeout=None):
        self.calls.append((verb, *args))
        if not self.up:
            raise VMError("REMOTE_UNREACHABLE", f"{verb}: ssh failed: connect timed out")
        name = args[0] if args else None
        if verb == "info":
            return {"ok": True, "arch": "x86_64", "golden": True, "version": 1}
        if verb == "start":
            if self.fail_start:
                raise VMError("QEMU_FAILED", "start: qemu exited")
            self.running[name] = True
            return {"ok": True, "cid": 3, "cpus": 4, "memory_mb": 4096}
        if verb == "stop":
            self.running[name] = False
            return {"ok": True}
        if verb == "status":
            return {"ok": True, "alive": self.running.get(name, False)}
        if verb == "console":
            return {"ok": True, "text": "Debian GNU/Linux 13\nlogin:"}
        if verb == "snapshot":
            self.snaps[args[1]] = self.host_id
            return {"ok": True}
        if verb == "snapshots":
            return {"ok": True, "names": sorted(self.snaps)}
        if verb == "drop-snapshot":
            self.snaps.pop(args[1], None)
            return {"ok": True}
        if verb == "restore":
            if args[1] not in self.snaps:
                raise VMError("NOT_FOUND", f"no snapshot {args[1]}")
            if self.snaps[args[1]] != self.host_id:
                raise VMError("WRONG_HOST", "made on another host")
            return {"ok": True}
        raise VMError("INVALID_VERB", verb)

    def bridge(self, name):
        self.calls.append(("bridge", name))
        if not self.up:
            ours, theirs = socket.socketpair()
            theirs.close()  # ssh gave up: the pipe closes at once
        else:
            ours, theirs = socket.socketpair()
            if self.answer:
                threading.Thread(target=self.agent.serve, args=(theirs,), daemon=True).start()
            else:
                self.bridges.append(theirs)  # connected, never answers
        self.bridges.append(ours)
        return Channel(ours.fileno(), ours.fileno(), close=ours.close)


class FakeLocal:
    """The Mac's VM, as the component sees it."""

    host = "local"

    def __init__(self, directory: Path):
        self.dir = directory
        self.cpus, self.memory_mb, self.console = 2, 768, []
        self.running, self.starts, self.renewed, self.snaps = False, 0, 0, []

    def provisioned(self): return True
    def alive(self): return self.running
    def renew(self, golden): self.running, self.renewed = False, self.renewed + 1
    def start(self, network=False): self.running, self.starts = True, self.starts + 1
    def stop(self, timeout=30.0): self.running = False
    def wait_agent(self, timeout=180.0): return {"pid": 1}
    def call(self, op, **params): return {"local": True, "op": op}
    def snapshot(self, name): self.snaps.append(name)
    def snapshots(self): return sorted(self.snaps)
    def drop_snapshot(self, name): self.snaps.remove(name)

    def restore(self, name):
        if name not in self.snaps:
            raise VMError("NOT_FOUND", f"no snapshot {name}")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.agent = load_agent()
        self.transport = FakeTransport(self.agent)
        self.remote = RemoteVirtualMachine(self.transport, "workshop", directory=self.tmp / "remote",
                                           call_timeout=5.0)
        self.local = FakeLocal(self.tmp / "vm-work")
        self.golden = object()

    def tearDown(self):
        for s in self.transport.bridges:
            s.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def selecting(self, fallback="local"):
        return SelectingVM(self.local, self.remote, fallback=fallback, probe_timeout=1.0)


class SSHArgvTest(unittest.TestCase):
    def setUp(self):
        self.ssh = SSHTransport(G16, Path("/k/aether-vm"), Path("/k/aether-vm.known_hosts"))

    def test_only_the_forced_command_no_forwarding_no_proxy(self):
        for verb, args in (("info", ()), ("start", ("workshop", "--fresh")), ("bridge", ("workshop",)),
                           ("console", ("workshop", "--tail", "150")), ("restore", ("workshop", "task-3"))):
            argv = self.ssh.argv(verb, *args)
            self.assertEqual(argv[-1 - len(args):], [verb, *args])
            self.assertEqual(argv[-2 - len(args)], G16)
            for flag in ("-L", "-R", "-D", "-A", "-W", "-M", "-S", "-J", "-N", "-f"):
                self.assertNotIn(flag, argv)
            joined = " ".join(argv)
            for word in ("ProxyCommand", "ProxyJump", "LocalForward", "RemoteForward", "DynamicForward",
                         "ControlMaster=auto", "ControlMaster=yes", "ForwardAgent=yes", "StrictHostKeyChecking=no",
                         "accept-new"):
                self.assertNotIn(word, joined)
            for option in ("StrictHostKeyChecking=yes", "BatchMode=yes", "IdentitiesOnly=yes", "ConnectTimeout=5",
                           "ServerAliveInterval=5", "ServerAliveCountMax=2", "ControlMaster=no",
                           "UserKnownHostsFile=/k/aether-vm.known_hosts"):
                self.assertIn(option, argv)
            self.assertIn("-T", argv)
            self.assertEqual(argv[argv.index("-i") + 1], "/k/aether-vm")
            self.assertEqual(argv[argv.index("-F") + 1], "/dev/null")  # no ssh_config can add any of the above
        self.assertNotIn("-L", SSH_OPTIONS)

    def test_names_verbs_and_hosts_are_checked(self):
        for bad in (("start", "../x"), ("start", "Workshop"), ("start", "a b"), ("start", "x;reboot"),
                    ("rm", "workshop"), ("start", "-oProxyCommand=x"), ("start", "a" * 33)):
            with self.assertRaises(VMError):
                self.ssh.argv(*bad)
        for host in ("-oProxyCommand=sh@x", "g16", "user@-x", "user@host;ls", ""):
            with self.assertRaises(VMError):
                SSHTransport(host, Path("k"), Path("kh"))
        remote = RemoteVirtualMachine(FakeTransport(None))
        with self.assertRaises(VMError) as caught:
            remote.snapshot("Task.1")
        self.assertEqual(caught.exception.code, "INVALID_NAME")

    def test_replies(self):
        self.assertEqual(parse_reply("info", 0, 'noise\n{"ok": true, "golden": true}\n')["golden"], True)
        for status, out, code in ((1, '{"ok": false, "code": "WRONG_HOST", "message": "no"}', "WRONG_HOST"),
                                  (255, "", "REMOTE_UNREACHABLE"), (0, "hello", "REMOTE_BAD_REPLY"),
                                  (0, "[1]", "REMOTE_BAD_REPLY")):
            with self.assertRaises(VMError) as caught:
                parse_reply("x", status, out, "Host key verification failed.")
            self.assertEqual(caught.exception.code, code)

    def test_run_goes_through_ssh_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "ssh"
            seen = Path(tmp) / "argv"
            fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {seen}\n'
                            "echo '{\"ok\": true, \"arch\": \"x86_64\", \"golden\": true, \"version\": 1}'\n")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            transport = SSHTransport(G16, Path("/k/key"), Path("/k/kh"), ssh=str(fake))
            self.assertEqual(transport.run("info")["arch"], "x86_64")
            self.assertEqual(seen.read_text().split("\n")[-3:-1], [G16, "info"])
            fake.write_text("#!/bin/sh\necho 'ssh: connect to host: Operation timed out' >&2\nexit 255\n")
            with self.assertRaises(VMError) as caught:
                transport.run("info")
            self.assertEqual(caught.exception.code, "REMOTE_UNREACHABLE")
            fake.write_text("#!/bin/sh\nsleep 5\n")
            with self.assertRaises(VMError) as caught:
                transport.run("info", timeout=0.5)
            self.assertEqual(caught.exception.code, "REMOTE_TIMEOUT")

    def test_a_bridge_is_a_process_whose_pipes_carry_the_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "ssh"
            fake.write_text("#!/bin/sh\nexec cat\n")  # an echo stands in for the agent
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            channel = SSHTransport(G16, Path("/k/key"), Path("/k/kh"), ssh=str(fake)).bridge("workshop")
            try:
                channel.send(b'{"id": 1}\n', time.monotonic() + 5)
                self.assertEqual(channel.readline(time.monotonic() + 5), b'{"id": 1}\n')
                self.assertTrue(channel.alive())
            finally:
                channel.close()
            self.assertFalse(channel.alive())


class RemoteVMTest(Base):
    def test_a_fresh_boot_and_calls_over_the_bridge(self):
        self.assertIsInstance(self.remote, VMBackend)
        self.remote.renew(None)
        self.remote.start()
        self.assertIn(("start", "workshop", "--fresh"), self.transport.calls)
        self.assertEqual((self.remote.cpus, self.remote.memory_mb), (4, 4096))
        self.assertTrue(self.remote.alive())
        self.assertEqual(self.remote.wait_agent(5)["pid"], os.getpid())  # the real agent's ping, over the pipe
        self.assertEqual(self.remote.call("ping")["uid"], os.getuid())
        self.assertEqual(sum(1 for c in self.transport.calls if c[0] == "bridge"), 1)  # one connection kept
        with self.assertRaises(VMError) as caught:
            self.remote.call("no.such.op")
        self.assertEqual(caught.exception.code, "UNKNOWN_OP")
        self.remote.stop()
        self.assertFalse(self.remote.alive())
        self.assertEqual(self.transport.calls[-1], ("stop", "workshop"))
        with self.assertRaises(VMError):
            self.remote.start(network=True)

    def test_a_broken_bridge_is_dropped_and_opened_again(self):
        self.remote.start()
        self.remote.call("ping")
        self.remote._channel.close()  # the ssh connection broke
        self.remote._channel.closed = False  # as if nobody noticed yet
        with self.assertRaises(VMError) as caught:
            self.remote.call("ping")
        self.assertEqual(caught.exception.code, "AGENT_UNAVAILABLE")
        self.assertIsNone(self.remote._channel)
        self.assertIn("pid", self.remote.call("ping"))
        self.assertEqual(sum(1 for c in self.transport.calls if c[0] == "bridge"), 2)

    def test_each_call_has_its_timeout(self):
        self.remote.call_timeout = 0.5
        self.transport.answer = False
        self.remote.start()
        began = time.monotonic()
        with self.assertRaises(VMError) as caught:
            self.remote.call("ping")
        self.assertEqual(caught.exception.code, "AGENT_UNAVAILABLE")
        self.assertLess(time.monotonic() - began, 3)

    def test_status_and_snapshots_are_not_asked_every_tick(self):
        self.remote.start()
        for _ in range(20):
            self.remote.alive()
            self.remote.snapshots()
        self.assertEqual(sum(1 for c in self.transport.calls if c[0] in ("status", "snapshots")), 1)
        self.assertTrue(self.remote.known_alive())
        self.assertEqual(self.remote.console[-1], "login:")


class SelectingVMTest(Base):
    def test_the_g16_when_it_answers(self):
        vm = self.selecting()
        self.assertIsNone(vm.host)
        vm.renew(self.golden)
        vm.start()
        self.assertEqual(vm.host, G16)
        self.assertEqual(vm.wait_agent(5)["pid"], os.getpid())
        self.assertEqual(self.local.starts, 0)
        self.assertEqual((vm.cpus, vm.memory_mb), (4, 4096))
        vm.stop()
        self.assertIsNone(vm.host)

    def test_the_mac_when_the_g16_is_away(self):
        self.transport.up = False
        vm = self.selecting()
        vm.renew(self.golden)
        vm.start()
        self.assertEqual(vm.host, "local")
        self.assertEqual((self.local.renewed, self.local.starts), (1, 1))
        self.assertTrue(vm.call("ping")["local"])
        self.assertEqual(vm.cpus, 2)

    def test_none_when_the_g16_is_away_and_there_is_no_fallback(self):
        self.transport.up = False
        vm = self.selecting(fallback="none")
        for step in (lambda: vm.renew(self.golden), vm.start):
            with self.assertRaises(VMError) as caught:
                step()
            self.assertEqual(caught.exception.code, "VM_AWAY")
        self.assertEqual(self.local.starts, 0)
        self.transport.up = True
        vm.start()
        self.assertEqual(vm.host, G16)

    def test_a_g16_that_cannot_boot_falls_back_before_anything_runs(self):
        self.transport.fail_start = True
        vm = self.selecting()
        vm.renew(self.golden)
        vm.start()
        self.assertEqual(vm.host, "local")
        self.assertEqual((self.local.renewed, self.local.starts), (1, 1))
        with self.assertRaises(VMError):
            self.selecting(fallback="none").start()

    def test_it_never_moves_a_running_vm(self):
        vm = self.selecting()
        vm.start()
        self.assertEqual(vm.host, G16)
        self.transport.up = False  # the G16 goes away mid-session
        vm.start()  # a second start of the same boot does not choose again
        self.assertEqual(vm.host, G16)
        self.assertIs(vm.current, self.remote)
        self.remote._alive_cache = (0.0, True)
        self.remote._failed_status = self.remote.unreachable_limit - 1  # 12-13: unreachable for a while now
        self.assertFalse(vm.alive())  # unreachable: the component will stop and boot again
        self.assertEqual(self.local.starts, 0)
        vm.stop()
        vm.start()
        self.assertEqual(vm.host, "local")  # only a new boot chooses again
        self.transport.up = True
        vm.start()
        self.assertEqual(vm.host, "local")
        self.assertTrue(vm.call("ping")["local"])
        vm.stop()
        vm.start()
        self.assertEqual(vm.host, G16)

    def test_restore_refuses_another_hosts_snapshot(self):
        vm = self.selecting()
        vm.start()
        vm.snapshot("task-1")
        self.assertEqual(vm.snapshots(), ["task-1"])
        vm.restore("task-1")  # the same host: fine
        vm.stop()
        self.transport.up = False
        vm.start()
        self.assertEqual(vm.host, "local")
        with self.assertRaises(VMError) as caught:
            vm.restore("task-1")
        self.assertEqual(caught.exception.code, "WRONG_HOST")
        vm.snapshot("task-2")
        vm.restore("task-2")
        vm.drop_snapshot("task-2")
        self.assertEqual(vm.snapshots(), [])
        # the G16 checks it again on its side (vmctl: snapshots carry their host and arch)
        self.transport.up = True
        self.transport.snaps["task-9"] = "mac/arm64"
        with self.assertRaises(VMError) as caught:
            self.remote.restore("task-9")
        self.assertEqual(caught.exception.code, "WRONG_HOST")


CAPABILITIES = {  # as before 12-13, plus M39's VM.Desktop: moving the VM must not change what may be asked of it,
    # or at what risk
    "VM.Snapshot": Risk.MEDIUM, "VM.Snapshots": Risk.LOW, "VM.Restore": Risk.HIGH, "VM.Checkpoint": Risk.LOW,
    "VM.Status": Risk.LOW, "VM.Run": Risk.MEDIUM, "VM.Story": Risk.LOW, "VM.Chess": Risk.LOW,
    "VM.Desktop": Risk.MEDIUM,
}


class ComponentTest(Base):
    def component(self, vm, **kw):
        component = VMComponent(vm, open_apps=(), on_demand=True, **kw)
        component.push = lambda *a, **k: None
        return component

    def test_capabilities_and_risks_are_unchanged(self):
        golden = VirtualMachine(self.tmp / "golden")
        for vm in (VirtualMachine(self.tmp / "vm"), self.selecting()):
            dmz = DMZ("VM")
            self.component(vm, fresh_from=golden).define(dmz)  # the workshop
            self.assertEqual({n: c.risk for n, c in dmz.capabilities.items()}, CAPABILITIES)
            # 12-13: a VM not booted fresh (the Operator's body) offers no desktop, and nothing else changes
            dmz = DMZ("VM")
            self.component(vm).define(dmz)
            self.assertEqual({n: c.risk for n, c in dmz.capabilities.items()},
                             {n: r for n, r in CAPABILITIES.items() if n != "VM.Desktop"})

    def test_the_workshop_on_the_g16(self):
        world = self.tmp / "world"
        (world / "workshop").mkdir(parents=True)
        self.agent.WORLD = str(world.resolve())
        self.agent.PYTHON = __import__("sys").executable
        golden = VirtualMachine(self.tmp / "golden")  # not provisioned on this Mac: the G16 has its own
        component = self.component(self.selecting(), fresh_from=golden)
        component.on_initialize()
        self.assertEqual(component.status()["host"], "none")
        result = component.on_request("VM.Run", {"name": "hello.py", "code": "print(6 * 7)"})
        self.assertTrue(result.ok, result)
        self.assertEqual(result.value["code"], 0)
        self.assertIn("42", result.value.get("out") or result.value.get("stdout") or str(result.value))
        self.assertIn(("start", "workshop", "--fresh"), self.transport.calls)
        self.assertEqual(component.status()["host"], G16)
        self.assertEqual(component.running(), {"alive": True, "host": G16})
        component._last_used -= component.idle_stop_after + 1
        component.tick()
        self.assertEqual(component.running()["alive"], False)

    def test_vm_away_is_a_refusal_not_a_crash(self):
        self.transport.up = False
        component = self.component(self.selecting(fallback="none"), fresh_from=VirtualMachine(self.tmp / "g"))
        component.on_initialize()
        result = component.on_request("VM.Chess", {"moves": []})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "VM_AWAY")

    def test_a_local_vm_status_reads_as_before(self):
        component = self.component(VirtualMachine(self.tmp / "vm"))
        self.assertNotIn("host", component.status())
        self.assertEqual(component.running(), {"alive": False, "host": "local"})

    def test_a_fresh_local_boot_is_made_by_the_vm(self):
        golden = VirtualMachine(self.tmp / "vm")
        golden.dir.mkdir()
        golden.disk.write_bytes(b"clean")
        golden.efi.write_bytes(b"efi")
        (golden.dir / "provisioned").write_text("yes")
        work = VirtualMachine(self.tmp / "vm-work")
        work.renew(golden)
        self.assertEqual((work.disk.read_bytes(), work.efi.read_bytes()), (b"clean", b"efi"))
        self.assertTrue(work.provisioned())
        with self.assertRaises(VMError) as caught:
            work.renew(VirtualMachine(self.tmp / "nothing"))
        self.assertEqual(caught.exception.code, "NOT_PROVISIONED")


class WiringTest(unittest.TestCase):
    def test_unset_host_builds_todays_vm(self):
        from aether.app.application import workshop_vm
        from aether.config import settings
        if "AETHER_VM_HOST" not in os.environ:
            self.assertEqual(settings.VM_HOST, "local")
            self.assertEqual(settings.VM_FALLBACK, "local")
        with tempfile.TemporaryDirectory() as tmp:
            golden = VirtualMachine(Path(tmp) / "vm")
            vm = workshop_vm(golden, host="local")
            self.assertIs(type(vm), VirtualMachine)
            self.assertEqual((vm.dir, vm.memory_mb, vm.cpus), (Path(tmp) / "vm-work", 768, 2))
            if "AETHER_VM_HOST" not in os.environ:
                self.assertIs(type(workshop_vm(golden)), VirtualMachine)
            chosen = workshop_vm(golden, host=G16)
            self.assertIsInstance(chosen, SelectingVM)
            self.assertEqual((chosen.remote.host, chosen.local.dir, chosen.fallback), (G16, vm.dir, "local"))
            with mock.patch.object(settings, "VM_FALLBACK", "none"):
                self.assertEqual(workshop_vm(golden, host=G16).fallback, "none")
            mistyped = workshop_vm(golden, host="g16; rm -rf /")
            self.assertIsNone(mistyped.remote)

    def test_the_daemon_asks_the_component_not_pgrep(self):
        from aether import daemon

        class App:
            class vm:
                @staticmethod
                def running():
                    return {"alive": True, "host": G16}

        with mock.patch("subprocess.run", side_effect=AssertionError("no pgrep")):
            self.assertTrue(daemon.hosting_vm_running(App()))
            self.assertEqual(daemon._vm_state(App()), {"alive": True, "host": G16})
        self.assertIsNone(daemon._vm_state(type("NoVM", (), {"vm": None})()))

    def test_top_reads_the_vm_from_the_daemon(self):
        from aether import top
        with tempfile.TemporaryDirectory() as tmp:
            d = top.collect(Path(tmp), status={"vm": {"alive": True, "host": G16}})
            self.assertEqual((d["vm_up"], d["vm_host"]), (True, G16))
            screen = "\n".join(text for text, _ in top.lines(d, 160))
            self.assertIn("workshop VM: up on 192.168.0.249", screen)
            d = top.collect(Path(tmp), status={"vm": {"alive": True, "host": "local"}})
            screen = "\n".join(text for text, _ in top.lines(d, 160))
            self.assertIn("workshop VM: up   leaks:", screen)
            d = top.collect(Path(tmp), status={})  # an older daemon: the process is looked for, as before
            self.assertIn("vm_up", d)
            self.assertNotIn("vm_host", d)


# ---------------------------------------------------------------------- 12-13: from the review of step 1


class VmctlTransport:
    """The Mac's verbs carried to the real vmctl (with fake processes) as ssh carries them: the words joined
    with spaces into SSH_ORIGINAL_COMMAND. Keeps the two halves of the contract honest with each other."""

    def __init__(self, root: Path, host="g16"):
        from test_vmctl import FakeRunner
        (root / "images").mkdir(parents=True)
        (root / "images" / "golden.qcow2").write_bytes(b"golden")
        (root / "vars").write_bytes(b"vars")
        self.target = G16
        self.ctl = vmctl.Ctl(root, FakeRunner(), host=host, arch="x86_64", ovmf_code="/c",
                             ovmf_vars=str(root / "vars"))
        self.verbs: list[str] = []

    def run(self, verb, *args, timeout=None):
        self.verbs.append(" ".join([verb, *args]))
        out = io.StringIO()
        status = vmctl.main([], environ={"SSH_ORIGINAL_COMMAND": " ".join([verb, *args])}, ctl=self.ctl, out=out)
        return parse_reply(verb, status, out.getvalue())


class SSHMoreTest(unittest.TestCase):
    def test_every_hardening_option_is_there(self):
        argv = SSHTransport(G16, Path("/k"), Path("/kh")).argv("info")
        options = {argv[i + 1] for i, w in enumerate(argv) if w == "-o"}
        for option in ("GlobalKnownHostsFile=/dev/null", "ClearAllForwardings=yes", "ForwardAgent=no",
                       "ForwardX11=no", "PermitLocalCommand=no", "ControlPath=none", "PasswordAuthentication=no",
                       "KbdInteractiveAuthentication=no", "UpdateHostKeys=no", "IdentitiesOnly=yes"):
            self.assertIn(option, options)
        for flag in ("-a", "-x", "-T"):
            self.assertIn(flag, argv[:argv.index(G16)])
        self.assertFalse([w for w in argv if w.lower().startswith(("-oproxy", "proxy", "localcommand"))])

    def test_ssh_is_never_run_through_a_shell(self):
        done = subprocess.CompletedProcess([], 0, '{"ok": true, "version": 1, "golden": true}\n', "")
        with mock.patch.object(remote_module.subprocess, "run", return_value=done) as run:
            SSHTransport(G16, Path("/k"), Path("/kh")).run("info")
        self.assertIsInstance(run.call_args.args[0], list)
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_a_trailing_newline_is_not_a_name(self):
        ssh = SSHTransport(G16, Path("/k"), Path("/kh"))
        for bad in ("workshop\n", "s1\n"):
            with self.assertRaises(VMError):
                ssh.argv("restore", "workshop", bad)
            with self.assertRaises(VMError):
                remote_module.check_name(bad)
        with self.assertRaises(VMError):
            SSHTransport(G16 + "\n", Path("/k"), Path("/kh"))

    def test_why_a_bridge_failed_is_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "ssh"
            fake.write_text("#!/bin/sh\necho 'aether-vmctl: NOT_RUNNING: workshop is not running' >&2\nexit 1\n")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            channel = SSHTransport(G16, Path("/k/key"), Path("/k/kh"), ssh=str(fake)).bridge("workshop")
            self.assertEqual(channel.readline(time.monotonic() + 5), b"")
            with self.assertLogs("aether.vm.remote", "WARNING") as logged:
                channel.close()
        self.assertIn("NOT_RUNNING", "\n".join(logged.output))


class RemoteMoreTest(Base):
    def test_a_failed_start_is_stopped_on_the_g16(self):
        self.transport.fail_start = True
        with self.assertRaises(VMError):
            self.remote.start()
        self.assertEqual(self.transport.calls[-1], ("stop", "workshop"))  # qemu may have come up all the same

    def test_a_refused_restore_leaves_the_running_vm_alone(self):
        self.remote.start()
        self.remote.call("ping")
        for name, code in (("nope", "NOT_FOUND"),):
            with self.assertRaises(VMError) as caught:
                self.remote.restore(name)
            self.assertEqual(caught.exception.code, code)
        self.assertNotIn(("stop", "workshop"), self.transport.calls)
        self.assertTrue(self.remote.alive())

    def test_no_ssh_for_snapshots_while_resting_or_away(self):
        self.remote.start()
        self.remote.snapshots()
        self.remote.stop()
        self.transport.calls.clear()
        for _ in range(5):  # resting: the last list stands
            self.remote.snapshots()
        self.assertEqual(self.transport.calls, [])
        self.remote.start()
        self.transport.up = False
        for _ in range(5):  # away while booted: once, then not again for a minute
            self.remote.snapshots()
        self.assertEqual(sum(1 for c in self.transport.calls if c[0] == "snapshots"), 1)


class SelectingMoreTest(Base):
    def test_no_switch_once_the_status_cache_is_old(self):
        vm = self.selecting()
        vm.renew(self.golden)
        vm.start()
        self.transport.up = False
        self.remote._alive_cache = (0.0, True)  # status_every has passed
        try:
            vm.start()
        except VMError:
            pass  # refusing is fine; moving the boot is not
        self.assertIs(vm.current, self.remote)
        self.assertEqual(self.local.starts, 0)

    def test_a_network_is_never_given_by_falling_back(self):
        vm = self.selecting()
        with mock.patch.object(self.local, "start", side_effect=AssertionError("local start")):
            with self.assertRaises(VMError) as caught:
                vm.start(network=True)
        self.assertEqual(caught.exception.code, "NO_NETWORK")

    def test_one_name_may_be_a_snapshot_on_both_computers(self):
        vm = self.selecting()
        vm.start()
        vm.snapshot("base")  # on the G16
        vm.stop()
        self.transport.up = False
        vm.start()
        vm.snapshot("base")  # on the Mac, in fallback
        vm.restore("base")
        vm.stop()
        self.transport.up = True
        vm.start()
        self.assertEqual(vm.host, G16)
        vm.restore("base")  # the G16 has its own "base"
        vm.drop_snapshot("base")
        vm.stop()
        self.transport.up = False
        vm.start()
        vm.restore("base")  # the Mac's is still known as the Mac's

    def test_what_the_g16_pruned_is_forgotten(self):
        vm = self.selecting()
        vm.start()
        vm.snapshot("old")
        real_run = self.transport.run

        def pruning(verb, *args, timeout=None):
            reply = real_run(verb, *args, timeout=timeout)
            return {**reply, "dropped": ["old"]} if verb == "snapshot" else reply

        self.transport.run = pruning
        vm.snapshot("new")
        self.assertNotIn("old", vm._origins())
        self.assertEqual(vm._origins()["new"], [G16])


class ContractTest(unittest.TestCase):
    """RemoteVirtualMachine against the real vmctl: what one side sends, the other must take."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.transport = VmctlTransport(Path(self.tmp.name) / "g16")
        self.vm = RemoteVirtualMachine(self.transport, "workshop", directory=Path(self.tmp.name) / "mac")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_fresh_boot_and_stop_against_the_real_vmctl(self):
        self.vm.renew(None)  # vmctl's stop of a VM that never ran must be fine
        self.vm.start()
        self.assertEqual((self.vm.cid, self.vm.cpus, self.vm.memory_mb), (100, 4, 4096))
        self.vm._alive_cache = (0.0, False)
        self.assertTrue(self.vm.alive())
        self.assertEqual(self.vm.snapshots(), [])
        self.assertTrue(self.vm.console is not None)
        self.vm.stop()
        self.assertFalse((Path(self.tmp.name) / "g16" / "work" / "workshop.qcow2").exists())

    def test_a_snapshot_of_the_running_workshop(self):
        # the Mac's VM snapshots a running VM (crash-consistent); so does vmctl, holding qemu for the copy
        self.vm.renew(None)
        self.vm.start()
        self.vm.snapshot("task-1")
        self.assertEqual(self.vm.snapshots(), ["task-1"])
        self.vm._alive_cache = (0.0, False)
        self.assertTrue(self.vm.alive())

    def test_a_restored_disk_is_what_boots(self):
        overlay = Path(self.tmp.name) / "g16" / "work" / "workshop.qcow2"
        self.vm.start()
        overlay.write_bytes(b"disk v1")
        self.vm.stop()
        self.vm.snapshot("s1")
        self.vm.renew(None)  # the next boot would be fresh...
        self.vm.restore("s1")  # ...until a snapshot is restored
        self.vm.start()
        self.assertEqual(overlay.read_bytes(), b"disk v1")

    def test_restore_of_a_running_workshop_stops_restores_and_boots_it(self):
        overlay = Path(self.tmp.name) / "g16" / "work" / "workshop.qcow2"
        self.vm.renew(None)
        self.vm.start()
        overlay.write_bytes(b"task 1 done")
        self.vm.snapshot("task-1")
        overlay.write_bytes(b"task 2 went wrong")
        with mock.patch.object(self.vm, "wait_agent", return_value={}):
            self.vm.restore("task-1")
        self.assertTrue(self.transport.ctl.alive("workshop"))
        self.assertEqual(overlay.read_bytes(), b"task 1 done")

    def test_a_vm_left_running_there_does_not_block_a_restore(self):
        self.vm.start()
        self.vm.stop()
        self.vm.snapshot("s1")
        self.transport.run("start", "workshop")  # an earlier daemon's qemu, unknown to this one
        self.vm.restore("s1")

    def test_another_hosts_snapshot_is_refused_by_vmctl(self):
        self.vm.start()  # persistent overlay
        self.vm.stop()
        self.vm.snapshot("task-1")
        other = VmctlTransport.__new__(VmctlTransport)
        other.target, other.verbs = G16, []
        other.ctl = vmctl.Ctl(self.transport.ctl.root, self.transport.ctl.runner, host="elsewhere",
                              arch="x86_64", ovmf_code="/c", ovmf_vars="/v")
        other.run("start", "workshop")
        elsewhere = RemoteVirtualMachine(other, "workshop", directory=Path(self.tmp.name) / "mac2")
        with self.assertRaises(VMError) as caught:
            elsewhere.restore("task-1")
        self.assertEqual(caught.exception.code, "WRONG_HOST")
        self.assertTrue(other.ctl.alive("workshop"))  # refused before anything was stopped


class UnchangedLocallyTest(unittest.TestCase):
    def test_a_local_workshop_is_provisioned_by_its_golden_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden, work = VirtualMachine(Path(tmp) / "vm"), VirtualMachine(Path(tmp) / "vm-work")
            work.dir.mkdir()
            work.disk.write_bytes(b"old clone")
            (work.dir / "provisioned").write_text("yes")
            with self.assertRaises(VMError):  # the work disk is there, the golden one is not
                VMComponent(work, open_apps=(), fresh_from=golden, on_demand=True).on_initialize()
            golden.dir.mkdir()
            golden.disk.write_bytes(b"clean")
            (golden.dir / "provisioned").write_text("yes")
            for path in (work.disk, work.dir / "provisioned"):
                path.unlink()
            component = VMComponent(work, open_apps=(), fresh_from=golden, on_demand=True)
            component.push = lambda *a, **k: None
            component.on_initialize()  # the work disk is made at boot

    def test_the_workshop_gate(self):
        from aether.app.application import workshop_possible
        with mock.patch.object(VirtualMachine, "provisioned", return_value=False):
            self.assertFalse(workshop_possible("local"))  # as before: no VM here, no workshop
            self.assertTrue(workshop_possible(G16))
        with mock.patch.object(VirtualMachine, "provisioned", return_value=True):
            self.assertTrue(workshop_possible("local"))

    def test_a_stray_vm_process_still_counts(self):
        from aether import daemon

        class App:
            class vm:
                @staticmethod
                def running():
                    return {"alive": False, "host": "local"}

        found = subprocess.CompletedProcess([], 0)
        with mock.patch("subprocess.run", return_value=found) as run:
            self.assertTrue(daemon.hosting_vm_running(App()))
        self.assertEqual(run.call_args.args[0][:2], ["pgrep", "-q"])

    def test_top_counts_a_stray_vm_process(self):
        from aether import top
        ps = "  1 100 /usr/bin/aether-vm\n"
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(top, "_run", side_effect=lambda *a, **k: ps if a[0] == "ps" else ""):
            d = top.collect(Path(tmp), status={"vm": {"alive": False, "host": "local"}})
        self.assertEqual((d["vm_up"], d["vm_host"]), (True, "local"))


class AwayTest(Base):
    def test_vm_away_does_not_use_up_the_boots(self):
        self.transport.up = False
        component = VMComponent(self.selecting(fallback="none"), open_apps=(), on_demand=True,
                                fresh_from=VirtualMachine(self.tmp / "g"))
        component.push = lambda *a, **k: None
        component.on_initialize()
        for _ in range(5):
            self.assertEqual(component.on_request("VM.Chess", {"moves": []}).code, "VM_AWAY")
        self.assertFalse(component._given_up)
        self.assertEqual(len(component._restarts), 0)


if __name__ == "__main__":
    unittest.main()


class BlipTest(Base):
    """12-13 review: the G16 is on Wi-Fi. A short drop must not end a game, and a stop it missed is asked again."""

    def boot(self):
        self.remote.renew(None)
        self.remote.start()
        self.remote.status_every = self.remote.retry_every = 0.0  # every question asks

    def test_a_short_drop_keeps_the_vm_alive(self):
        self.boot()
        self.transport.up = False
        for _ in range(self.remote.unreachable_limit - 1):
            self.assertTrue(self.remote.alive())
            self.assertTrue(self.remote.unreachable)
        self.transport.up = True
        self.assertTrue(self.remote.alive())
        self.assertFalse(self.remote.unreachable)
        self.transport.up = False  # the count starts again after an answer
        self.assertTrue(self.remote.alive())

    def test_a_drop_that_lasts_ends_the_vm_but_is_marked_unreachable(self):
        self.boot()
        self.transport.up = False
        results = [self.remote.alive() for _ in range(self.remote.unreachable_limit)]
        self.assertEqual(results[-1], False)
        self.assertTrue(self.remote.unreachable)

    def test_an_answered_dead_vm_is_dead_at_once(self):
        self.boot()
        self.transport.running["workshop"] = False
        self.assertFalse(self.remote.alive())
        self.assertFalse(self.remote.unreachable)

    def test_a_stop_that_did_not_reach_the_g16_is_asked_again(self):
        self.boot()
        self.transport.up = False
        self.remote.stop()
        self.assertTrue(self.remote.stop_owed)
        self.remote.settle_every = 0.0
        self.assertFalse(self.remote.settle())  # still away
        self.assertTrue(self.remote.stop_owed)
        self.transport.up = True
        self.assertTrue(self.remote.settle())
        self.assertFalse(self.remote.stop_owed)
        self.assertFalse(self.transport.running["workshop"])
        self.assertEqual(self.transport.calls[-1], ("stop", "workshop"))

    def test_a_new_daemon_stops_what_an_earlier_one_left_running(self):
        self.transport.running["workshop"] = True  # left by an earlier daemon
        vm = self.selecting()
        self.assertTrue(vm.stop_owed)
        self.assertTrue(vm.settle())
        self.assertFalse(self.transport.running["workshop"])
        self.assertFalse(vm.stop_owed)

    def test_settle_never_stops_the_vm_in_use_and_waits_between_tries(self):
        vm = self.selecting()
        vm.renew(self.golden)
        vm.start()
        self.remote.stop_owed = True
        self.assertTrue(vm.settle())  # the G16's VM is the current one: nothing to do
        self.assertTrue(self.transport.running["workshop"])
        vm.stop()
        self.transport.up = False
        vm.stop  # noqa: B018
        self.remote.stop_owed, self.remote._settled_at = True, 0.0
        before = len(self.transport.calls)
        vm.settle()
        vm.settle()  # within settle_every: not asked twice
        self.assertEqual(len(self.transport.calls) - before, 1)

    def test_the_component_rides_out_a_drop_and_does_not_spend_its_restarts(self):
        world = self.tmp / "world"
        (world / "workshop").mkdir(parents=True)
        self.agent.WORLD = str(world.resolve())
        self.agent.PYTHON = __import__("sys").executable
        component = VMComponent(self.selecting(), open_apps=(), on_demand=True,
                                fresh_from=VirtualMachine(self.tmp / "golden"))
        component.push = lambda *a, **k: None
        component.on_initialize()
        self.assertTrue(component.on_request("VM.Run", {"name": "a.py", "code": "print(1)"}).ok)
        self.remote.status_every, self.remote.retry_every = 0.0, 60.0
        self.transport.up = False
        component.vm.call = lambda op, **p: {"pid": 1}  # the bridge rides out the drop (ServerAlive)
        component.tick()
        component.tick()  # within retry_every: not asked again
        self.assertEqual(self.remote._failed_status, 1)
        self.assertEqual(component.restarts, 0)  # one missed answer: still the same VM
        self.remote.retry_every, self.remote._alive_cache = 0.0, (0.0, True)
        for _ in range(3):  # the third missed answer: gone; booted again (on this Mac), not charged
            component.tick()
            if component.restarts:
                break
        self.assertEqual(component.restarts, 1)
        self.assertEqual(len(component._restarts), 0)
        self.assertEqual(component.vm.host, "local")
        self.assertTrue(component.running().get("stop_owed"))  # the G16's qemu may still run


class FallbackLogTest(Base):
    def test_falling_back_to_the_mac_is_a_warning(self):
        self.transport.up = False
        vm = self.selecting()
        with self.assertLogs("aether.vm.remote", level="WARNING") as logs:
            vm.renew(self.golden)
        self.assertTrue(any("booting the VM on this Mac" in line for line in logs.output))
