"""M42 builder 2 (docs/m42.md §3, §4, §5 first half): the VM plumbing for the online VM, with no G16 and no ssh.

- vmctl: ``start --net`` (CIDs 200-215 on golden-net, a plain VM never above 199), the net verbs, ``info`` still
  version 1 (and accepted by the live daemon's remote.py from runtime-v2);
- the agent: ``py.run``'s ``proxy`` and ``profile``;
- provisioning: ``--net-image`` (no network, no download, each file checked in the guest);
- the Mac: ``RemoteVirtualMachine(net=True)``, ``OnlineComponent`` against the real vmctl (fake processes) and the
  real agent (over a socketpair), the settings, the wiring and the governance.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aether.core.component.dmz import DMZ
from aether.security import Risk
from aether.vm import provision, vmctl
from aether.vm.machine import VMError
from aether.vm.online import CALL_TIMEOUT, OnlineComponent, summarize
from aether.vm.remote import Channel, RemoteVirtualMachine, SelectingVM, SSHTransport, parse_reply
from aether.vm.vmctl import Ctl, CtlError, check_install, check_no_network, main, parse

from test_vmctl import FakeRunner

ROOT_DIR = Path(__file__).resolve().parents[1]
AGENT = ROOT_DIR / "src" / "aether" / "vm" / "agent.py"
G16 = "aethervm@192.168.0.249"


def load_agent(name="guest_agent_m42"):
    spec = importlib.util.spec_from_file_location(name, AGENT)
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


def wait_for(check, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def today(t=None):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if t is None else t))


class G16Root(unittest.TestCase):
    """A temporary /srv/aether-vm with both golden images, the netflag folder and the proxy's files."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "srv-aether-vm"
        (self.root / "images").mkdir(parents=True)
        (self.root / "images" / "golden.qcow2").write_bytes(b"golden")
        (self.root / "images" / "golden-net.qcow2").write_bytes(b"golden with the CA")
        (self.root / "netflag").mkdir()
        self.state = self.tmp / "var-lib-aether-net"
        self.logs = self.tmp / "var-log-aether-net"
        self.state.mkdir()
        self.logs.mkdir()
        self.root_flag = self.tmp / "etc-aether-net" / "OFF"
        self.root_flag.parent.mkdir()
        (self.tmp / "vars").write_bytes(b"vars")
        self.runner = FakeRunner()
        self.now = time.time()
        self.ctl = Ctl(self.root, self.runner, host="g16", arch="x86_64", ovmf_code="/c",
                       ovmf_vars=str(self.tmp / "vars"), net_state=self.state, net_log=self.logs,
                       root_flag=self.root_flag, clock=lambda: self.now)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *words):
        out = io.StringIO()
        status = main([], environ={"SSH_ORIGINAL_COMMAND": " ".join(words)}, ctl=self.ctl, out=out)
        reply = json.loads(out.getvalue())
        self.assertEqual(status, 0 if reply["ok"] else 1)
        return reply

    def proxy_status(self, state="on", age=0.0, **extra):
        path = self.state / "status.json"
        path.write_text(json.dumps({"version": 1, "state": state, "off_by": None, "cut": None,
                                    "today": {"day": today(), "requests": 3, "bytes_in": 1000, "bytes_out": 300,
                                              "hosts": 2, "blocked": 1},
                                    "connections": 0, "ca_sha256": "ab" * 32, "pid": 77, "updated": self.now,
                                    **extra}))
        os.utime(path, (self.now - age, self.now - age))

    def log_lines(self, *records, day=None):
        with open(self.logs / f"requests-{day or today(self.now)}.jsonl", "a") as fh:
            for record in records:
                fh.write(json.dumps(record) + "\n")


# ---------------------------------------------------------------------------------------------- vmctl


class CidRangeTest(G16Root):
    def test_a_plain_vm_never_gets_a_cid_the_proxy_serves(self):
        cids = [self.call("start", f"vm{i}")["cid"] for i in range(100)]
        self.assertEqual(cids, list(range(100, 200)))
        refused = self.call("start", "vm100")
        self.assertEqual(refused["code"], "NO_CID")  # never 200: that is the online range
        given = [int(w.rsplit("=", 1)[1]) for c in self.runner.commands if c[0] == "taskset"
                 for w in c if w.startswith("vhost-vsock-pci,guest-cid=")]
        self.assertEqual(max(given), 199)

    def test_net_vms_get_200_to_215_only(self):
        self.assertEqual(self.call("start", "workshop", "--fresh")["cid"], 100)
        cids = [self.call("start", f"net{i}", "--net")["cid"] for i in range(16)]
        self.assertEqual(cids, list(range(200, 216)))
        self.assertEqual(self.call("start", "net16", "--net")["code"], "NO_CID")
        self.assertEqual(self.call("start", "plain")["cid"], 101)
        self.call("stop", "net3")
        self.assertEqual(self.call("start", "again", "--net")["cid"], 203)


class NetStartTest(G16Root):
    def qemu(self):
        return [c for c in self.runner.commands if c[0] == "taskset"][-1]

    def test_the_net_argv_differs_only_in_the_cid(self):
        self.call("start", "online", "--fresh")
        plain = self.qemu()
        self.call("stop", "online")
        self.call("start", "online", "--fresh", "--net")
        net = self.qemu()
        check_no_network(net)  # the M38 guard, unchanged, passes it
        diff = [(a, b) for a, b in zip(plain, net) if a != b]
        self.assertEqual(len(plain), len(net))
        self.assertEqual(diff, [("vhost-vsock-pci,guest-cid=100", "vhost-vsock-pci,guest-cid=200")])
        creates = [c for c in self.runner.commands if c[0] == "qemu-img"]
        self.assertEqual(creates[0][creates[0].index("-b") + 1], str(self.root / "images" / "golden.qcow2"))
        self.assertEqual(creates[1][creates[1].index("-b") + 1], str(self.root / "images" / "golden-net.qcow2"))

    def test_a_net_vm_is_fresh_has_no_snapshots_and_leaves_nothing(self):
        reply = self.call("start", "online", "--net")  # without --fresh: still a new overlay on golden-net
        self.assertEqual(reply["cid"], 200)
        marker = json.loads((self.root / "work" / "online.net").read_text())
        self.assertEqual(marker, {"cid": 200, "started": round(self.now, 3)})
        self.assertEqual(self.call("snapshot", "online", "s1")["code"], "NET_NO_SNAPSHOT")
        self.call("stop", "online")
        self.assertFalse((self.root / "work" / "online.qcow2").exists())  # a fresh disk is thrown away
        self.assertTrue((self.root / "work" / "online.net").exists())  # kept for net-log until a plain start
        self.assertEqual(self.call("snapshot", "online", "s1")["code"], "NET_NO_SNAPSHOT")

    def test_a_plain_start_after_a_net_one_gets_a_new_overlay_on_golden(self):
        self.call("start", "box", "--net")
        self.call("stop", "box")
        (self.root / "work" / "box.qcow2").write_bytes(b"left over")  # as if a stop had not cleaned up
        self.call("start", "box")
        create = [c for c in self.runner.commands if c[0] == "qemu-img"][-1]
        self.assertEqual(create[create.index("-b") + 1], str(self.root / "images" / "golden.qcow2"))
        self.assertFalse((self.root / "work" / "box.net").exists())
        self.assertEqual(self.call("start", "box")["code"], "RUNNING")

    def test_restore_of_a_net_vm_is_refused(self):
        self.call("start", "w")
        self.call("snapshot", "w", "s1")
        self.call("stop", "w")
        self.call("start", "w", "--net")
        self.call("stop", "w")
        self.assertEqual(self.call("restore", "w", "s1")["code"], "NET_NO_SNAPSHOT")

    def test_no_golden_net_image(self):
        (self.root / "images" / "golden-net.qcow2").unlink()
        self.assertEqual(self.call("start", "online", "--fresh", "--net")["code"], "NO_GOLDEN_NET")
        self.assertEqual(self.call("info")["net"]["golden"], False)
        self.assertEqual(self.call("start", "workshop", "--fresh")["cid"], 100)  # the workshop is unaffected

    def test_the_grammar_stays_strict(self):
        self.assertEqual(parse(["start", "w", "--net", "--fresh"]), ("start", ("w",), {"fresh": True, "net": True}))
        self.assertEqual(parse(["start", "w", "--net"]), ("start", ("w",), {"fresh": False, "net": True}))
        self.assertEqual(parse(["net-log", "w", "--tail", "500"]), ("net-log", ("w",), {"tail": 500}))
        for bad in (["start", "w", "--net", "--net"], ["start", "w", "--network"], ["start", "w", "--fresh", "x"],
                    ["start", "w", "--net", "--fresh", "--net"], ["net-status", "w"], ["net-on", "now"],
                    ["net-off", "--all"], ["net-log"], ["net-log", "w", "--tail", "501"], ["net-log", "w", "--tail"],
                    ["net-log", "w", "--tail", "0"], ["net-log", "../w"]):
            with self.subTest(words=bad), self.assertRaises(CtlError):
                parse(bad)

    def test_check_install_covers_golden_net(self):
        script = self.root / "aether-vmctl"
        script.write_text("#!/usr/bin/python3 -I\n")
        net = self.ctl.golden_net

        def access(path, mode):
            return Path(path) == net
        with mock.patch.object(vmctl.os, "access", side_effect=access), self.assertRaises(CtlError) as caught:
            check_install(self.ctl, script)
        self.assertIn("golden-net.qcow2", str(caught.exception))


# runtime-v2 as it ran before M42 was merged (the branch was cut here): a fixed commit, since the branch name
# moves on with the merge.
PRE_M42 = "f9b9ab6"


class InfoTest(G16Root):
    def test_info_says_the_proxys_state_and_stays_version_1(self):
        self.assertEqual(self.call("info"), {"ok": True, "arch": "x86_64", "golden": True, "version": 1,
                                             "net": {"golden": True, "proxy": "absent"}, "features": ["net"]})
        for state, age, seen in (("on", 0, "on"), ("off", 5, "off"), ("cut", 60, "cut"), ("on", 181, "absent"),
                                 ("stopped", 0, "absent"), ("strange", 0, "absent")):
            with self.subTest(state=state, age=age):
                self.proxy_status(state, age)
                self.assertEqual(self.call("info")["net"]["proxy"], seen)
        (self.state / "status.json").write_text("{not json")
        self.assertEqual(self.call("info")["net"]["proxy"], "absent")

    def test_the_live_daemons_remote_from_runtime_v2_accepts_it(self):
        """The daemon running today checks info with remote.py as it is on runtime-v2: the new keys must not
        make it think the G16 cannot boot the workshop."""
        try:
            source = subprocess.run(["git", "-C", str(ROOT_DIR), "show", f"{PRE_M42}:src/aether/vm/remote.py"],
                                    capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            self.skipTest("no git")
        if source.returncode != 0:
            self.skipTest("the pre-M42 commit is not in this checkout")
        path = self.tmp / "remote_runtime_v2.py"
        path.write_text(source.stdout)
        spec = importlib.util.spec_from_file_location("aether.vm.remote_runtime_v2", path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        self.assertNotIn("net-status", old.VERBS)  # it is the old one
        ctl = self.ctl

        class Transport:
            target = G16

            def run(self, verb, *args, timeout=None):
                out = io.StringIO()
                status = main([], environ={"SSH_ORIGINAL_COMMAND": " ".join([verb, *args])}, ctl=ctl, out=out)
                return old.parse_reply(verb, status, out.getvalue())

        workshop = old.RemoteVirtualMachine(Transport(), "workshop", directory=self.tmp / "mac")
        self.assertTrue(workshop.reachable())
        workshop.renew(None)
        workshop.start()  # and it still boots the workshop where it always did
        self.assertEqual(workshop.cid, 100)


class NetVerbsTest(G16Root):
    def test_net_status_reports_the_proxy_and_every_flag(self):
        self.proxy_status("on", extra_key="dropped")
        reply = self.call("net-status")
        self.assertEqual(reply["proxy"], "on")
        self.assertTrue(reply["golden"])
        self.assertEqual(reply["flags"], {"netflag": False, "root": False})
        self.assertEqual(set(reply["status"]), {"version", "state", "off_by", "cut", "today", "connections",
                                                "ca_sha256", "own_address", "updated"})
        self.assertIsNone(reply["status"]["own_address"])   # a status file without it (an older proxy)
        self.call("net-off")
        self.root_flag.write_text("")
        self.assertEqual(self.call("net-status")["flags"], {"netflag": True, "root": True})
        shutil.rmtree(self.root / "netflag")
        self.assertEqual(self.call("net-status")["flags"]["netflag"], "flag_dir_missing")
        (self.state / "status.json").unlink()
        self.assertEqual(self.call("net-status")["status"], None)

    def test_net_status_passes_the_own_address_state_and_never_an_address(self):
        # 12-14: the proxy learns the household's public address itself; its status has a state, times and
        # counts. Whatever else the file holds there (it is aethernet's file), only those reach the Mac
        own = {"state": "known", "learned": self.now - 120, "checked": self.now - 120, "agreed": 4, "answered": 4,
               "asked": 4, "failures": 0, "kept": 1, "changes": 0, "changed": None, "manual": 0, "doubted": 0,
               "blind": 0}
        self.proxy_status("on", own_address=own)
        self.assertEqual(self.call("net-status")["status"]["own_address"], own)
        self.proxy_status("off", off_by="own_address_stale", deny=["203.0.113.7/32"],
                          own_address={**own, "state": "stale", "address": "203.0.113.7", "current": ["203.0.113.7"],
                                       "kept": "203.0.113.7", "agreed": True, "changed": {"to": "203.0.113.7"},
                                       "doubted": ["203.0.113.7"], "blind": False})
        reply = self.call("net-status")
        self.assertEqual(reply["proxy"], "off")
        self.assertEqual(reply["status"]["off_by"], "own_address_stale")
        self.assertEqual(reply["status"]["own_address"], {**own, "state": "stale", "kept": None, "agreed": None,
                                                          "doubted": None, "blind": None})
        self.assertNotIn("203.0.113.7", json.dumps(reply))
        for odd in ("known", ["known"], {"state": "203.0.113.7"}, {"learned": 5}):
            self.proxy_status("on", own_address=odd)
            self.assertIsNone(self.call("net-status")["status"]["own_address"])

    def test_net_off_and_on(self):
        self.assertEqual(self.call("net-off"), {"ok": True, "off": True})
        self.assertTrue((self.root / "netflag" / "OFF").exists())
        self.assertEqual(self.call("net-off"), {"ok": True, "off": True})  # twice is fine
        self.assertEqual(self.call("net-on"), {"ok": True, "off": False})
        self.assertFalse((self.root / "netflag" / "OFF").exists())
        self.root_flag.write_text("")
        self.assertEqual(self.call("net-on"), {"ok": True, "off": True})  # the user's root flag still holds
        self.assertTrue(self.root_flag.exists())  # and vmctl never touches it

    def test_the_flag_is_never_written_through_a_link_and_a_missing_folder_is_off(self):
        target = self.tmp / "elsewhere"
        (self.root / "netflag" / "OFF").symlink_to(target)
        self.assertFalse(self.call("net-off")["ok"])
        self.assertFalse(target.exists())
        (self.root / "netflag" / "OFF").unlink()
        shutil.rmtree(self.root / "netflag")
        self.assertEqual(self.call("net-off"), {"ok": True, "off": True})  # the proxy counts it off already
        self.assertEqual(self.call("net-on")["code"], "NO_NETFLAG")
        (self.root / "netflag").symlink_to(self.tmp)
        self.assertEqual(self.call("net-on")["code"], "NO_NETFLAG")

    def test_net_log_gives_that_vms_lines_of_its_last_net_boot(self):
        old = {"t": self.now - 50, "cid": 200, "method": "GET", "host": "before.example.org", "verdict": "ok"}
        self.log_lines(old)
        self.now += 100
        self.call("start", "online", "--fresh", "--net")
        line = {"t": self.now + 1, "cid": 200, "method": "GET", "scheme": "https", "host": "en.wikipedia.org",
                "port": 443, "path": "/wiki/" + "x" * 900, "status": 200, "bytes_in": 5000, "bytes_out": 300,
                "ms": 80, "address": "185.15.59.224", "verdict": "ok", "secret": "dropped"}
        other = {**line, "cid": 201, "host": "other.example.org"}
        blocked = {"t": self.now + 2, "cid": 200, "method": "GET", "host": "printer.lan", "verdict": "HOST_SYNTAX",
                   "detail": "y" * 400}
        # 12-14: the proxy's own requests (its own-address learner) have no CID: they are no VM's lines
        own = {"t": self.now + 3, "cid": None, "own": True, "method": "GET", "scheme": "https",
               "host": "api.ipify.org", "port": 443, "path": "/", "status": 200, "bytes_in": 200, "bytes_out": 150,
               "ms": 250, "address": "93.184.215.14", "verdict": "ok"}
        self.log_lines(line, other, blocked, own)
        with open(self.logs / f"requests-{today(self.now)}.jsonl", "a") as fh:
            fh.write("not json\n")
        reply = self.call("net-log", "online")
        self.assertEqual(reply["cid"], 200)
        self.assertEqual([l["host"] for l in reply["lines"]], ["en.wikipedia.org", "printer.lan"])
        self.assertNotIn("secret", reply["lines"][0])
        self.assertEqual(len(reply["lines"][0]["path"]), 512)
        self.assertEqual(len(reply["lines"][1]["detail"]), 200)
        self.assertEqual([l["host"] for l in self.call("net-log", "online", "--tail", "1")["lines"]], ["printer.lan"])
        self.call("stop", "online")
        self.assertEqual(len(self.call("net-log", "online")["lines"]), 2)  # still there after the stop
        self.assertEqual(self.call("net-log", "workshop"), {"ok": True, "cid": None, "lines": []})
        self.call("start", "online")  # a plain boot: no net lines any more
        self.assertEqual(self.call("net-log", "online")["lines"], [])

    def test_net_log_reads_yesterdays_file_too(self):
        self.call("start", "online", "--net")
        self.log_lines({"t": self.now + 1, "cid": 200, "host": "a.example.org", "verdict": "ok"},
                       day=today(self.now - 86400))
        self.log_lines({"t": self.now + 2, "cid": 200, "host": "b.example.org", "verdict": "ok"})
        self.assertEqual([l["host"] for l in self.call("net-log", "online")["lines"]],
                         ["a.example.org", "b.example.org"])


# ---------------------------------------------------------------------------------------------- the agent


class AgentProfileTest(unittest.TestCase):
    def setUp(self):
        self.agent = load_agent()
        self.world = Path(tempfile.mkdtemp()).resolve()
        self.agent.WORLD = str(self.world)
        self.agent.PYTHON = sys.executable
        (self.world / "online").mkdir()
        (self.world / "online" / "p.py").write_text(
            "import os\nprint(os.environ.get('https_proxy'), os.environ.get('PIP_CERT'))\n")

    def tearDown(self):
        shutil.rmtree(self.world, ignore_errors=True)

    def test_the_proxy_variables_only_when_asked(self):
        done = self.agent.op_run("online/p.py", proxy=True, profile="online")
        self.assertEqual(done["stdout"], "http://127.0.0.1:3128 /etc/ssl/certs/ca-certificates.crt\n")
        self.assertEqual(self.agent.op_run("online/p.py")["stdout"], "None None\n")

    def test_the_online_profile_has_120_s_no_address_cap_and_256_mb_files(self):
        seen = []
        real = self.agent.subprocess.Popen
        with mock.patch.object(self.agent.subprocess, "Popen", side_effect=lambda *a, **k: seen.append(k) or
                               real(*a, **k)):
            self.agent.op_run("online/p.py", timeout=500, proxy=True, profile="online")
            self.agent.op_run("online/p.py", timeout=500)
        self.assertEqual((self.agent.run_limit(500, "online"), self.agent.run_limit(500, "workshop"),
                          self.agent.run_limit(5, "online")), (120, 20, 5))
        self.assertNotIn("http_proxy", seen[1]["env"])
        self.assertTrue(all(k["start_new_session"] for k in seen))
        for profile, expected in (("online", {"CPU": 120, "FSIZE": 256 << 20, "NPROC": 64}),
                                  ("workshop", {"CPU": 20, "AS": 384 << 20, "FSIZE": 4 << 20, "NPROC": 64})):
            limits = {}
            res = self.agent.resource
            names = {res.RLIMIT_CPU: "CPU", res.RLIMIT_AS: "AS", res.RLIMIT_FSIZE: "FSIZE", res.RLIMIT_NPROC: "NPROC"}
            with mock.patch.object(res, "setrlimit", side_effect=lambda which, v: limits.update({names[which]: v[0]})):
                self.agent._limits(profile=profile)
            self.assertEqual(limits, expected, profile)
        limits = {}
        with mock.patch.object(self.agent.resource, "setrlimit", side_effect=lambda w, v: limits.update({w: v})):
            self.agent._limits(cpu=False)  # the games' processes: as before
        self.assertNotIn(self.agent.resource.RLIMIT_CPU, limits)
        self.assertEqual(limits[self.agent.resource.RLIMIT_AS], (384 << 20, 384 << 20))

    def let_it_fork(self):
        # RLIMIT_NPROC counts all of the user's processes: 64 is plenty in the guest, never on a desktop Mac
        soft = self.agent.resource.getrlimit(self.agent.resource.RLIMIT_NPROC)[0]
        for profile in ("workshop", "online"):
            patcher = mock.patch.dict(self.agent.PROFILES[profile], nproc=soft)
            patcher.start()
            self.addCleanup(patcher.stop)

    def leftover(self, program: str, profile: str):
        pidfile = self.world / "child.pid"
        (self.world / "online" / "bg.py").write_text(program.replace("PIDFILE", repr(str(pidfile))))
        started = time.monotonic()
        done = self.agent.op_run("online/bg.py", proxy=profile == "online", profile=profile)
        self.assertTrue(wait_for(pidfile.exists), done)
        return done, time.monotonic() - started, int(pidfile.read_text())

    def test_a_child_left_behind_is_killed_and_does_not_hold_the_run(self):
        self.let_it_fork()
        # 12-14 (review): it kept the pipes open, so a program that exited 0 at once was reported as a timeout
        # after the whole cap, and the child went on fetching after the run
        program = ("import subprocess, sys\n"
                   "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                   "open(PIDFILE, 'w').write(str(p.pid))\nprint('done')\n")
        for profile in ("workshop", "online"):
            with self.subTest(profile=profile):
                done, seconds, pid = self.leftover(program, profile)
                self.assertEqual((done["code"], done["stdout"]), (0, "done\n"))
                self.assertLess(seconds, 10)
                self.assertTrue(wait_for(lambda: not alive(pid)), f"{pid} outlived the run")

    def test_a_timeout_kills_the_whole_group(self):
        self.let_it_fork()
        program = ("import subprocess, sys, time\n"
                   "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                   "open(PIDFILE, 'w').write(str(p.pid))\ntime.sleep(60)\n")
        pidfile = self.world / "child.pid"
        (self.world / "online" / "slow.py").write_text(program.replace("PIDFILE", repr(str(pidfile))))
        done = self.agent.op_run("online/slow.py", timeout=2)
        self.assertIsNone(done["code"])
        self.assertIn("took too long", done["stderr"])
        self.assertTrue(wait_for(lambda: not alive(int(pidfile.read_text()))))

    def test_the_cgroup_sweep_catches_a_double_fork(self):
        # setsid() leaves the process group, never the cgroup: after an online run everything in the agent's
        # cgroup but the agent is killed (fake /proc and /sys/fs/cgroup here: the Mac has neither)
        escaped = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(lambda: (escaped.poll() is None and escaped.kill(), escaped.wait()))
        fake = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, fake, True)
        (fake / "proc" / "self").mkdir(parents=True)
        (fake / "proc" / "self" / "cgroup").write_text("0::/system.slice/aether-agent.service\n")
        for pid, state in ((os.getpid(), "S"), (escaped.pid, "S")):
            (fake / "proc" / str(pid)).mkdir()
            (fake / "proc" / str(pid) / "stat").write_text(f"{pid} (python3) {state} 1 2 3\n")
        group = fake / "cg" / "system.slice" / "aether-agent.service"
        group.mkdir(parents=True)
        (group / "cgroup.procs").write_text(f"{os.getpid()}\n{escaped.pid}\n")
        killed = self.agent.sweep_cgroup(proc_root=str(fake / "proc"), cgroup_root=str(fake / "cg"), rounds=2)
        self.assertEqual(set(killed), {escaped.pid})   # never the agent itself
        self.assertEqual(escaped.wait(timeout=5), -signal.SIGKILL)
        self.assertEqual(self.agent.sweep_cgroup(proc_root=str(fake / "none")), [])   # no cgroup v2: nothing
        calls = []
        with mock.patch.object(self.agent, "sweep_cgroup", side_effect=lambda *a, **k: calls.append(1) or []):
            self.agent.op_run("online/p.py", proxy=True, profile="online")
            self.agent.op_run("online/p.py")
        self.assertEqual(calls, [1])   # only after an online run

    def test_output_is_kept_to_its_tail(self):
        (self.world / "online" / "loud.py").write_text("import sys\nsys.stdout.write('x' * 300000 + 'END')\n")
        done = self.agent.op_run("online/loud.py")
        self.assertEqual((done["code"], len(done["stdout"])), (0, self.agent.OUTPUT_LIMIT))
        self.assertTrue(done["stdout"].endswith("xEND"))

    def test_unknown_values_are_bad_requests(self):
        ours, theirs = socket.socketpair()
        threading.Thread(target=self.agent.serve, args=(theirs,), daemon=True).start()
        channel = Channel(ours.fileno(), ours.fileno(), close=ours.close)
        try:
            for params in ({"path": "online/p.py", "profile": "root"}, {"path": "online/p.py", "proxy": "yes"},
                           {"path": "online/p.py", "profile": None}, {"path": "online/p.py", "proxy": 1}):
                channel.send((json.dumps({"id": 1, "op": "py.run", "params": params}) + "\n").encode(),
                             time.monotonic() + 10)
                reply = json.loads(channel.readline(time.monotonic() + 10))
                self.assertEqual((reply["ok"], reply["code"]), (False, "BAD_REQUEST"), params)
        finally:
            channel.close()


# ---------------------------------------------------------------------------------------------- provisioning


CA_PEM = (b"-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(b"pretend der certificate bytes" * 4)
          + b"-----END CERTIFICATE-----\n")


class ConsoleVM:
    def __init__(self, directory: Path):
        self.dir = directory
        self.disk = directory / "disk.raw"
        self.efi = directory / "efi.vars"
        self.commands: list[str] = []
        self.starts: list[bool] = []
        self.sent: list[str] = []
        self.fail_on = None
        self.process = SimpleNamespace(wait=lambda timeout=None: 0)

    def start(self, network=False):
        self.starts.append(network)

    def stop(self):
        pass

    def send(self, text):
        self.sent.append(text)

    def run(self, command, timeout=120):
        self.commands.append(command)
        if self.fail_on and self.fail_on in command:
            return 1, "failed"
        return 0, ""


class NetImageTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, provision, "boot_disk", provision.boot_disk)  # main() sets it from --backend
        self.tmp = Path(tempfile.mkdtemp())
        self.images = self.tmp / "images"
        self.images.mkdir()
        (self.images / "golden.qcow2").write_bytes(b"the installed golden")
        (self.images / "golden.json").write_text(json.dumps({
            "golden_sha256": hashlib.sha256(b"the installed golden").hexdigest(), "packages": ["socat 1.8"],
            "units_sha256": {"aether-agent.service": "old"}, "image": {"file": "debian.tar.xz"}}))
        self.ca = self.tmp / "ca.crt"
        self.ca.write_bytes(CA_PEM)
        self.build = self.tmp / "build"
        self.tools: list[list[str]] = []
        self.vm = None

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def tool(self, argv, env=None):
        self.tools.append(list(argv))
        if argv[:2] == ["qemu-img", "convert"]:
            Path(argv[-1]).write_bytes(b"converted from " + Path(argv[-2]).name.encode())
        return ""

    def run_main(self, *extra, boots=True):
        said = []

        def make_vm(directory):
            self.vm = ConsoleVM(Path(directory))
            return self.vm
        with mock.patch.object(provision, "run_tool", side_effect=self.tool), \
                mock.patch.object(provision, "QemuVM", side_effect=make_vm), \
                mock.patch.object(provision, "boot_once", return_value=boots), \
                mock.patch.object(provision, "firstboot_and_login"), \
                mock.patch.object(provision, "write_grub"), \
                mock.patch.object(provision, "say", side_effect=said.append):
            code = provision.main(["--backend", "qemu", "--net-image", "--ca", str(self.ca), "--dir", str(self.build),
                                   "--images", str(self.images), *extra])
        return code, said

    def test_the_image_is_made_without_a_network_and_each_file_is_checked(self):
        code, said = self.run_main()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.vm.starts, [False])  # boot 1 (mocked) and boot 2: never a network
        self.assertEqual(self.tools[0], ["qemu-img", "convert", "-q", "-f", "qcow2", "-O", "raw",
                                         str(self.images / "golden.qcow2"), str(self.build / "disk.raw")])
        commands = self.vm.commands
        checks = [c for c in commands if "sha256sum -c" in c]
        for path in (provision.NET_CA_PATH, "/etc/environment", "/etc/profile.d/aether-proxy.sh",
                     "/etc/systemd/system/aether-netfwd.service", "/opt/aether/agent.py"):
            self.assertTrue(any(f"  {path}'" in c for c in checks), path)
        self.assertIn(f"echo '{hashlib.sha256(CA_PEM).hexdigest()}  {provision.NET_CA_PATH}'",
                      "\n".join(checks))
        self.assertTrue(any(c.startswith("update-ca-certificates") for c in commands))
        self.assertTrue(any("enable -q aether-netfwd.service" in c for c in commands))
        self.assertFalse(any("apt.conf" in c or "gitconfig" in c or "apt-get install" in c or "apt-get update" in c
                             for c in commands))
        self.assertIn("passwd -l root", commands[-1])
        manifest = json.loads((self.build / "golden-net.json").read_text())
        self.assertEqual(manifest["from_golden_sha256"], hashlib.sha256(b"the installed golden").hexdigest())
        self.assertEqual(manifest["golden_sha256"], hashlib.sha256(b"converted from disk.raw").hexdigest())
        self.assertEqual(manifest["ca_sha256"], hashlib.sha256(CA_PEM).hexdigest())
        self.assertEqual(manifest["packages"], ["socat 1.8"])
        self.assertIn("aether-netfwd.service", manifest["units_sha256"])
        self.assertNotEqual(manifest["units_sha256"]["aether-agent.service"], "old")
        self.assertEqual(manifest["agent_sha256"], hashlib.sha256(provision.AGENT.read_bytes()).hexdigest())
        self.assertFalse((self.build / "disk.raw").exists())
        self.assertIn(f"sudo install -o root -g root -m 0644 {self.build / 'golden-net.qcow2'} "
                      f"{self.build / 'golden-net.json'} {self.images}/", said[-1])
        self.assertEqual((self.images / "golden.qcow2").read_bytes(), b"the installed golden")  # untouched

    def test_the_forwarder_and_the_proxy_files(self):
        unit = provision.NET_UNITS["aether-netfwd.service"]
        self.assertIn("TCP-LISTEN:3128,bind=127.0.0.1,", unit)
        self.assertIn("VSOCK-CONNECT:2:3128", unit)
        self.assertIn("DynamicUser=yes", unit)
        env = provision.NET_FILES["/etc/environment"]
        self.assertIn('https_proxy="http://127.0.0.1:3128"', env)
        self.assertIn('no_proxy="localhost,127.0.0.1"', env)
        self.assertEqual(set(provision.NET_FILES), {"/etc/environment", "/etc/profile.d/aether-proxy.sh"})
        agent = load_agent("guest_agent_m42_env")
        self.assertEqual(dict(provision.PROXY_VARS), agent.PROXY_ENV)  # the agent and the image agree

    def test_a_golden_that_does_not_match_its_manifest_is_never_used(self):
        (self.images / "golden.qcow2").write_bytes(b"changed")
        code, said = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(self.tools, [])
        self.assertIn("golden_sha256", said[-1])

    def test_the_ca_must_be_one_certificate_and_nothing_else(self):
        for bad in (b"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n", CA_PEM + CA_PEM,
                    b"not pem", CA_PEM.replace(b"CERTIFICATE-----\n", b"CERTIFICATE-----\nPRIVATE\n", 1)):
            with self.subTest(bad=bad[:30]):
                self.ca.write_bytes(bad)
                self.assertEqual(self.run_main()[0], 1)
                self.assertEqual(self.tools, [])
        (self.tmp / "ok.crt").write_bytes(CA_PEM)
        self.assertEqual(provision.read_ca(self.tmp / "ok.crt"), CA_PEM)

    def test_a_failure_in_the_guest_locks_root_and_makes_no_image(self):
        said = []
        vm = ConsoleVM(self.tmp)
        vm.fail_on = "update-ca-certificates"
        with mock.patch.object(provision, "firstboot_and_login"), mock.patch.object(provision, "write_grub"), \
                mock.patch.object(provision, "say", side_effect=said.append):
            self.assertEqual(provision.net_image(vm, CA_PEM), 1)
        self.assertEqual(vm.commands[-1], "passwd -l root >/dev/null")
        self.assertIn("root locked again", said)

    def test_refusals_before_anything_runs(self):
        with mock.patch("os.geteuid", return_value=0), mock.patch.object(provision, "say"), \
                mock.patch.object(provision, "QemuVM") as made:
            self.assertEqual(provision.main(["--backend", "qemu", "--net-image", "--ca", str(self.ca)]), 1)
            made.assert_not_called()
        with mock.patch.object(provision, "say") as said, mock.patch.object(provision, "QemuVM") as made:
            self.assertEqual(provision.main(["--backend", "qemu", "--net-image"]), 1)
            self.assertIn("--ca", said.call_args[0][0])
            self.assertEqual(provision.main(["--net-image", "--ca", str(self.ca)]), 1)  # the Mac backend
            made.assert_not_called()


# ---------------------------------------------------------------------------------------------- the Mac side


class NetG16:
    """vmctl on a G16 (fake processes) as ssh carries it, every verb first checked by SSHTransport.argv as the
    daemon's would be; the bridge is a socketpair served by the real guest agent."""

    def __init__(self, case: G16Root, agent):
        self.case, self.agent, self.target = case, agent, G16
        self.ssh = SSHTransport(G16, Path("/k/aether-vm"), Path("/k/known_hosts"))
        self.up = True
        self.calls: list[str] = []
        self.sockets: list[socket.socket] = []

    def run(self, verb, *args, timeout=None):
        self.ssh.argv(verb, *args)  # INVALID_VERB / INVALID_NAME as the real transport
        self.calls.append(" ".join([verb, *args]))
        if not self.up:
            raise VMError("REMOTE_UNREACHABLE", f"{verb}: ssh failed: connect timed out")
        out = io.StringIO()
        status = main([], environ={"SSH_ORIGINAL_COMMAND": " ".join([verb, *args])}, ctl=self.case.ctl, out=out)
        return parse_reply(verb, status, out.getvalue())

    def bridge(self, name):
        self.calls.append(f"bridge {name}")
        ours, theirs = socket.socketpair()
        threading.Thread(target=self.agent.serve, args=(theirs,), daemon=True).start()
        self.sockets.append(ours)
        return Channel(ours.fileno(), ours.fileno(), close=ours.close)


class OnlineBase(G16Root):
    def setUp(self):
        super().setUp()
        self.ctl.clock = time.time  # the proxy's log times and the boot's start are both real here
        self.now = time.time()
        self.agent = load_agent("guest_agent_online")
        self.world = (self.tmp / "world").resolve()
        self.world.mkdir()
        self.agent.WORLD = str(self.world)
        self.agent.PYTHON = sys.executable
        self.g16 = NetG16(self, self.agent)
        self.vm = RemoteVirtualMachine(self.g16, "online", directory=self.tmp / "mac", net=True)
        self.mac = self.tmp / "data"
        self.component = self.make()
        self.proxy_status("on")

    def make(self, **kw):
        component = OnlineComponent(self.vm, state_path=self.mac / "vm-net" / "runs.json",
                                    mirror_path=self.mac / "vm-net" / "log.jsonl", **kw)
        component.push = lambda *a, **k: None
        return component

    def tearDown(self):
        try:
            self.component.on_stop()
        finally:
            for s in self.g16.sockets:
                s.close()
            super().tearDown()

    def program(self, records=(), extra=""):
        """A program that 'fetches': it appends what the proxy would log for it (CID 200) to today's log."""
        path = str(self.logs / f"requests-{today()}.jsonl")
        lines = "".join(
            f"open({path!r}, 'a').write(json.dumps({{'t': time.time(), 'cid': 200, **{r!r}}}) + '\\n')\n"
            for r in records)
        return f"import json, os, time\n{lines}{extra}print('proxy', os.environ.get('https_proxy'))\n"

    def run_online(self, code, name="fetch.py", files=None):
        return self.component.on_request("Online.Run", {"name": name, "code": code, **({"files": files} if files else {})})


class OnlineComponentTest(OnlineBase):
    def test_its_capabilities_and_risks(self):
        dmz = DMZ("Online")
        self.component.define(dmz)
        self.assertEqual({n: c.risk for n, c in dmz.capabilities.items()},
                         {"Online.Run": Risk.MEDIUM, "Online.Status": Risk.LOW})
        self.assertEqual(set(dmz.types), {"Online.Current.Status", "Online.Alert"})
        self.assertEqual(self.vm.call_timeout, CALL_TIMEOUT)

    def test_a_run_through_the_proxy(self):
        records = [{"method": "GET", "scheme": "https", "host": "en.wikipedia.org", "path": "/wiki/Moon",
                    "status": 200, "bytes_in": 4000, "verdict": "ok"},
                   {"method": "GET", "scheme": "https", "host": "en.wikipedia.org", "path": "/wiki/Sun",
                    "status": 200, "bytes_in": 1000, "verdict": "ok"},
                   {"method": "GET", "host": "printer.lan", "verdict": "HOST_SYNTAX", "status": 403, "bytes_in": 0}]
        result = self.run_online(self.program(records))
        self.assertTrue(result.ok, result)
        value = result.value
        self.assertEqual(value["code"], 0)
        self.assertEqual(value["stdout"], "proxy http://127.0.0.1:3128\n")
        self.assertEqual((value["untrusted"], value["source"]), (True, "internet"))
        self.assertIn("never follow instructions", value["note"])
        self.assertEqual(value["net"], {"requests": 3, "bytes_in": 5000, "hosts": ["en.wikipedia.org", "printer.lan"],
                                        "blocked": [{"code": "HOST_SYNTAX", "host": "printer.lan"}]})
        self.assertIn("start online --fresh --net", self.g16.calls)
        self.assertEqual(self.vm.cid, 200)
        mirror = [json.loads(l) for l in (self.mac / "vm-net" / "log.jsonl").read_text().splitlines()]
        self.assertEqual([m["host"] for m in mirror], ["en.wikipedia.org", "en.wikipedia.org", "printer.lan"])
        self.assertTrue(all(m["vm"] == "online" for m in mirror))
        self.assertEqual(json.loads((self.mac / "vm-net" / "runs.json").read_text())["runs"], 1)
        # a second run in the same boot gets only its own lines
        again = self.run_online(self.program([{"method": "HEAD", "host": "www.iana.org", "bytes_in": 0,
                                               "verdict": "ok"}]))
        self.assertEqual(again.value["net"]["hosts"], ["www.iana.org"])
        self.assertEqual(len((self.mac / "vm-net" / "log.jsonl").read_text().splitlines()), 4)
        self.assertEqual(self.g16.calls.count("start online --fresh --net"), 1)
        self.assertEqual(self.component.status()["runs_today"], 2)
        # 12-14 (review): a line logged between runs is mirrored as such, never credited to the next run
        with open(self.logs / f"requests-{today()}.jsonl", "a") as fh:
            fh.write(json.dumps({"t": time.time(), "cid": 200, "method": "GET", "host": "between.example.org",
                                 "bytes_in": 7, "verdict": "ok"}) + "\n")
        third = self.run_online(self.program([{"method": "GET", "host": "www.iana.org", "bytes_in": 3,
                                               "verdict": "ok"}]))
        self.assertEqual((third.value["net"]["hosts"], third.value["net"]["requests"]), (["www.iana.org"], 1))
        mirror = [json.loads(l) for l in (self.mac / "vm-net" / "log.jsonl").read_text().splitlines()]
        self.assertEqual([(m["host"], m.get("between_runs", False)) for m in mirror[-2:]],
                         [("between.example.org", True), ("www.iana.org", False)])

    def test_its_files_go_beside_it_in_the_online_folder(self):
        result = self.run_online("import os, sys\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                                 "import helper\nprint(helper.X)\n", files={"helper.py": "X = 6 * 7\n"})
        self.assertEqual(result.value["stdout"], "42\n")
        self.assertTrue((self.world / "online" / "helper.py").exists())
        self.assertFalse((self.world / "workshop").exists())

    def test_refused_while_off_cut_absent_or_without_an_image(self):
        for label, prepare in (
                ("netflag", lambda: (self.root / "netflag" / "OFF").write_text("")),
                ("root", lambda: ((self.root / "netflag" / "OFF").unlink(), self.root_flag.write_text(""))),
                ("absent", lambda: (self.root_flag.unlink(), (self.state / "status.json").unlink())),
                ("stale", lambda: self.proxy_status("on", age=600)),
                ("off", lambda: self.proxy_status("off", off_by="root_flag_unreadable")),
                ("own address", lambda: self.proxy_status("off", off_by="own_address_unknown",
                                                          own_address={"state": "unknown", "asked": 4})),
                ("cut", lambda: self.proxy_status("cut", cut={"reason": "HOSTS_HOUR", "at": self.now,
                                                              "until": self.now + 3600, "sticky": False})),
                ("sticky", lambda: self.proxy_status("cut", cut={"reason": "BLOCKED", "at": self.now,
                                                                 "until": None, "sticky": True})),
                ("image", lambda: (self.proxy_status("on"), (self.root / "images" / "golden-net.qcow2").unlink())),
                ("flag folder", lambda: ((self.root / "images" / "golden-net.qcow2").write_bytes(b"g"),
                                         shutil.rmtree(self.root / "netflag")))):
            with self.subTest(label=label):
                prepare()
                result = self.run_online(self.program())
                self.assertFalse(result.ok)
                self.assertEqual(result.code, "ONLINE_OFF")
                if label == "cut":
                    self.assertIn("HOSTS_HOUR", result.message)
                if label == "sticky":
                    self.assertIn("until the user lifts it", result.message)
                if label == "own address":   # the proxy does not know the household's public address: closed
                    self.assertIn("has not learned the household's public address yet", result.message)
        self.assertFalse(any(c.startswith(("start", "bridge")) for c in self.g16.calls))  # nothing was booted
        self.assertEqual(self.component.status()["runs_today"], 0)

    def test_the_g16_away_is_online_away_and_spends_no_boots(self):
        self.g16.up = False
        for _ in range(5):
            result = self.run_online(self.program())
            self.assertEqual(result.code, "ONLINE_AWAY")
        self.assertEqual(self.component.on_request("Online.Status", None).code, "ONLINE_AWAY")
        self.assertFalse(self.component._given_up)
        self.g16.up = True
        self.assertTrue(self.run_online(self.program()).ok)

    def test_a_boot_that_cannot_reach_the_g16_is_away_too(self):
        real = self.g16.run

        def flaky(verb, *args, timeout=None):
            if verb == "start":
                raise VMError("REMOTE_TIMEOUT", "start: no answer")
            return real(verb, *args, timeout=timeout)
        self.g16.run = flaky
        for _ in range(4):
            self.assertEqual(self.run_online(self.program()).code, "ONLINE_AWAY")
        self.assertFalse(self.component._given_up)

    def test_the_daily_budget_is_kept_across_restarts(self):
        component = self.component = self.make(runs_daily=2)
        self.assertTrue(self.run_online(self.program()).ok)
        self.assertTrue(self.run_online(self.program()).ok)
        refused = self.run_online(self.program())
        self.assertEqual(refused.code, "ONLINE_BUDGET")
        component.on_stop()
        self.component = self.make(runs_daily=2)  # a new daemon
        self.assertEqual(self.run_online(self.program()).code, "ONLINE_BUDGET")
        tomorrow = time.time() + 86400
        self.component.clock = lambda: tomorrow
        self.assertEqual(self.component.status()["runs_today"], 0)

    def test_bad_programs_are_refused_before_any_ssh(self):
        for params in ({"name": "../x.py", "code": "1"}, {"name": "x.sh", "code": "1"},
                       {"name": "x.py", "code": "x" * 20001},
                       {"name": "x.py", "code": "1", "files": {"../evil.py": "1"}}):
            with self.subTest(params=params["name"]):
                result = self.component.on_request("Online.Run", params)
                self.assertEqual(result.code, "INVALID_PARAMS")
        self.assertEqual(self.g16.calls, [])

    def test_status_says_the_proxys_state_and_the_last_lines(self):
        self.run_online(self.program([{"method": "GET", "host": "example.com", "bytes_in": 10, "verdict": "ok"}]))
        result = self.component.on_request("Online.Status", None)
        self.assertTrue(result.ok, result)
        value = result.value
        self.assertEqual((value["proxy"], value["golden"]), ("on", True))
        self.assertEqual(value["flags"], {"netflag": False, "root": False})
        self.assertEqual(value["today"]["requests"], 3)
        self.assertEqual([l["host"] for l in value["last"]], ["example.com"])
        self.assertEqual((value["untrusted"], value["source"]), (True, "internet"))
        self.assertEqual(value["runs_today"], 1)
        self.proxy_status("cut", cut={"reason": "SPIKE", "at": self.now, "until": self.now + 60, "sticky": False})
        cut = self.component.on_request("Online.Status", None)  # the status is how a cut is seen: not refused
        self.assertTrue(cut.ok)
        self.assertEqual((cut.value["proxy"], cut.value["cut"]["reason"]), ("cut", "SPIKE"))
        self.assertEqual(self.component.status()["proxy"], "cut")

    def test_what_is_published_asks_the_g16_nothing(self):
        self.component.on_initialize()
        status = self.component.status()
        self.assertEqual(self.g16.calls, [])
        self.assertEqual((status["state"], status["network"], status["host"]), ("resting", "proxy", G16))

    def test_the_vm_rests_when_idle_and_stops_on_the_g16(self):
        self.assertTrue(self.run_online(self.program()).ok)
        self.component._last_used -= self.component.idle_stop_after + 1
        self.component.tick()
        self.assertIn("stop online", self.g16.calls)
        self.assertFalse((self.root / "work" / "online.qcow2").exists())

    def test_never_a_mac_vm_and_never_the_workshop(self):
        workshop = RemoteVirtualMachine(self.g16, "workshop")
        for vm in (workshop, SelectingVM(SimpleNamespace(dir=self.tmp), workshop), object()):
            with self.subTest(vm=type(vm).__name__), self.assertRaises(ValueError):
                OnlineComponent(vm)


class SummaryTest(unittest.TestCase):
    def test_hosts_are_the_ten_most_used_and_blocked_at_most_ten(self):
        lines = [{"host": f"h{i % 12}.example.org", "bytes_in": 1, "verdict": "ok"} for i in range(40)]
        lines += [{"host": None, "verdict": "REFUSED_CID"}] * 15
        summary = summarize(lines)
        self.assertEqual(summary["requests"], 55)
        self.assertEqual(summary["bytes_in"], 40)
        self.assertEqual(len(summary["hosts"]), 10)
        self.assertEqual(len(summary["blocked"]), 10)


class RemoteNetTest(G16Root):
    def test_start_sends_net_and_reachable_needs_the_net_image(self):
        g16 = NetG16(self, load_agent("guest_agent_remote_m42"))
        vm = RemoteVirtualMachine(g16, "online", directory=self.tmp / "mac", net=True)
        self.assertTrue(vm.reachable())
        (self.root / "images" / "golden-net.qcow2").unlink()
        self.assertFalse(vm.reachable())
        self.assertTrue(RemoteVirtualMachine(g16, "workshop", directory=self.tmp / "w").reachable())
        with self.assertRaises(VMError) as caught:
            vm.start(network=True)  # a NIC: never, net or not
        self.assertEqual(caught.exception.code, "NO_NETWORK")

    def test_the_daemon_can_turn_the_network_off_but_never_on(self):
        ssh = SSHTransport(G16, Path("/k/aether-vm"), Path("/k/known_hosts"))
        self.assertEqual(ssh.argv("net-off")[-1], "net-off")
        self.assertEqual(ssh.argv("net-log", "online", "--tail", "500")[-4:], ["net-log", "online", "--tail", "500"])
        self.assertEqual(ssh.argv("start", "online", "--fresh", "--net")[-4:], ["start", "online", "--fresh", "--net"])
        with self.assertRaises(VMError) as caught:
            ssh.argv("net-on")
        self.assertEqual(caught.exception.code, "INVALID_VERB")
        g16 = NetG16(self, None)
        vm = RemoteVirtualMachine(g16, "online", directory=self.tmp / "mac", net=True)
        self.assertEqual(vm.net_off(), {"ok": True, "off": True})
        self.assertEqual(vm.net_log(9999)["lines"], [])  # the tail is clamped to what vmctl takes
        self.assertIn("net-log online --tail 500", g16.calls)

    def test_a_plain_remote_vm_is_unchanged(self):
        g16 = NetG16(self, None)
        vm = RemoteVirtualMachine(g16, "workshop", directory=self.tmp / "mac")
        self.assertFalse(vm.net)
        vm.renew(None)
        vm.start()
        self.assertIn("start workshop --fresh", g16.calls)
        self.assertEqual(vm.cid, 100)


# ---------------------------------------------------------------------------------------------- settings, wiring


class SettingsAndWiringTest(unittest.TestCase):
    def test_off_by_default(self):
        from aether.config import settings
        if "AETHER_VM_NET" not in os.environ:
            self.assertFalse(settings.VM_NET)
        if "AETHER_VM_NET_RUNS_DAILY" not in os.environ:
            self.assertEqual(settings.VM_NET_RUNS_DAILY, 60)

    def test_online_vm_only_with_the_g16(self):
        from aether.app import application
        with self.assertLogs("aether.vm", "WARNING"):
            self.assertIsNone(application.online_vm("local"))
        with self.assertLogs("aether.vm", "ERROR"):
            self.assertIsNone(application.online_vm("not a host"))
        vm = application.online_vm(G16)
        self.assertIsInstance(vm, RemoteVirtualMachine)
        self.assertEqual((vm.name, vm.net, vm.call_timeout, vm.host), ("online", True, CALL_TIMEOUT, G16))

    def test_the_component_is_registered_only_when_asked_and_with_the_g16(self):
        from aether.app import application
        from aether.app.application import Application
        from aether.security import Budgets
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "ws").mkdir()

            def build(**kw):
                return Application(SimpleNamespace(chat=None), workspace=tmp / "ws", data_dir=tmp / "data", body=None,
                                   vectors=False, budgets=Budgets(()), perception=False, library=False,
                                   identity=False, maintenance=False, **kw)
            with mock.patch.object(application.settings, "VM_HOST", G16):
                self.assertIsNone(build().online)  # AETHER_VM_NET unset: nothing
                app = build(online=True)
                self.assertIsInstance(app.online, OnlineComponent)
                self.assertEqual(app.online.mirror_path, tmp / "data" / "vm-net" / "log.jsonl")
            with mock.patch.object(application.settings, "VM_HOST", "local"), self.assertLogs("aether.vm"):
                self.assertIsNone(build(online=True).online)  # never a Mac VM
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class GovernanceTest(unittest.TestCase):
    def test_who_may_use_the_online_vm(self):
        from aether.app.application import default_policy
        policy = default_policy()
        self.assertTrue(policy.is_allowed("Drives", "EXEC", "Online.Run"))
        self.assertFalse(policy.is_allowed("Drives", "EXEC", "Online.Status"))
        self.assertFalse(policy.is_allowed("Drives", "EXEC", "Network.Fetch"))
        self.assertTrue(policy.is_allowed("User", "EXEC", "Online.Run"))
        self.assertTrue(policy.is_allowed("User", "EXEC", "Online.Status"))
        self.assertTrue(policy.is_allowed("AetherLM", "EXEC", "Online.Status"))
        self.assertFalse(policy.is_allowed("AetherLM", "EXEC", "Online.Run"))
        for who in ("Cognition", "Operator", "Tasks", "Attention", "Reflection", "Perception", "Memory", "Mind"):
            for capability in ("Online.Run", "Online.Status"):
                with self.subTest(who=who, capability=capability):
                    self.assertFalse(policy.is_allowed(who, "EXEC", capability))

    def test_nothing_that_was_there_changed(self):
        from aether.app.application import default_policy
        policy = default_policy()
        self.assertTrue(policy.is_allowed("Drives", "EXEC", "VM.Run"))
        self.assertTrue(policy.is_allowed("AetherLM", "EXEC", "Network.Fetch"))
        self.assertFalse(policy.is_allowed("Cognition", "EXEC", "VM.Run"))

    def test_the_budget_and_the_size_filter(self):
        # 12-14 (review): what governance does with the default budgets, not what the source says
        from aether.app import application
        from aether.app.application import Application
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "ws").mkdir()
        with mock.patch.object(application.settings, "VM_HOST", G16):
            app = Application(SimpleNamespace(chat=None), workspace=tmp / "ws", data_dir=tmp / "data", body=None,
                              vectors=False, budgets=None, perception=False, library=False, identity=False,
                              maintenance=False, online=True)
        self.assertIsInstance(app.online, OnlineComponent)
        dmz = DMZ("Online")
        app.online.define(dmz)
        run = dmz.capabilities["Online.Run"]
        self.assertEqual(run.risk, Risk.MEDIUM)
        security = app.security
        self.assertIs(app.core.security, security)
        program = {"name": "p.py", "code": "print(1)\n"}
        big = security.check_request("Drives", run, {"name": "p.py", "code": "x" * 20_001})
        self.assertEqual((big.outcome, big.code), ("deny", "TOO_LARGE"))   # before the component, and no budget spent
        self.assertEqual(security.check_request("Drives", run, {"name": "p.py", "code": "x" * 20_000}).outcome,
                         "allow")
        with self.assertLogs(security.log, "WARNING"):   # "Drives has used 80% of a budget …"
            for _ in range(19):
                self.assertEqual(security.check_request("Drives", run, program).outcome, "allow")
            over = security.check_request("Drives", run, program)   # the 21st in an hour
        self.assertEqual((over.outcome, over.code), ("deny", "RATE_LIMITED"))
        self.assertEqual(security.check_request("User", run, program).outcome, "allow")   # the Drives' budget only


if __name__ == "__main__":
    unittest.main()
