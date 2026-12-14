"""The G16 side of the VM (12-13, docs/vm-g16-plan.md): vmctl, image checksums, the Linux boot disk.

Nothing here starts qemu or touches a real disk: a fake runner records the commands and plays the
processes, and every file lives in a temporary root.
"""

import hashlib
import io
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether.vm import provision
from aether.vm import vmctl
from aether.vm.images import IMAGES, verify_extracted, verify_image
from aether.vm.machine import VMError
from aether.vm.provision import LinuxBootDisk, MacBootDisk
from aether.vm.vmctl import Ctl, CtlError, Runner, check_install, check_no_network, main, parse, pump, qemu_command


class FakeRunner:
    def __init__(self):
        self.commands: list[list[str]] = []
        self.running: dict[int, str] = {}
        self.signals: list[tuple[int, int]] = []
        self.next_pid = 4000

    def run(self, argv):
        self.commands.append(list(argv))
        if argv[0] == "qemu-img":
            Path(argv[-1]).write_bytes(b"QFI\xfb overlay")
        return ""

    def spawn(self, argv, log):
        self.commands.append(list(argv))
        self.next_pid += 1
        self.running[self.next_pid] = argv[argv.index("-name") + 1]
        return self.next_pid

    def alive(self, pid, name):
        return self.running.get(pid) == f"aether-{name}"

    def kill(self, pid, sig):
        self.signals.append((pid, sig))
        if sig in (signal.SIGTERM, signal.SIGKILL):  # SIGSTOP/SIGCONT only hold it
            self.running.pop(pid, None)

    def sleep(self, seconds):
        pass


class Root(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "images").mkdir()
        (self.root / "images" / "golden.qcow2").write_bytes(b"golden")
        self.vars = self.root / "OVMF_VARS.fd"
        self.vars.write_bytes(b"vars")
        self.runner = FakeRunner()
        self.ctl = self.make()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, host="g16", arch="x86_64"):
        return Ctl(self.root, self.runner, host=host, arch=arch, ovmf_code="/fake/OVMF_CODE.fd",
                   ovmf_vars=str(self.vars), net_state=self.root / "net-state", net_log=self.root / "net-log",
                   root_flag=self.root / "etc-aether-net" / "OFF")

    def call(self, *words, environ=None, ctl=None):
        out = io.StringIO()
        status = main(list(words), environ=environ or {}, ctl=ctl or self.ctl, out=out)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        reply = json.loads(lines[0])
        self.assertEqual(status, 0 if reply["ok"] else 1)
        return reply


def command(**kw):
    base = dict(overlay=Path("/r/work/w.qcow2"), efi_vars=Path("/r/work/w.efi.vars"),
                console=Path("/r/run/w.console"), console_log=Path("/r/run/w.console.log"))
    return qemu_command("workshop", 100, **{**base, **kw})


class QemuCommandTest(unittest.TestCase):
    def test_the_command_has_no_network_and_the_sandbox(self):
        argv = command()
        self.assertEqual(argv[:4], ["taskset", "-c", "12-19", "qemu-system-x86_64"])
        self.assertIn("-nodefaults", argv)
        self.assertIn("-no-user-config", argv)
        self.assertEqual(argv[argv.index("-nic") + 1], "none")
        self.assertEqual(argv[argv.index("-sandbox") + 1],
                         "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny")
        self.assertIn("vhost-vsock-pci,guest-cid=100", argv)
        self.assertEqual(argv[argv.index("-smp") + 1], "4")
        self.assertEqual(argv[argv.index("-m") + 1], "4096")
        text = " ".join(argv).lower()
        for bad in ("netdev", "user,", "tap,", "hostfwd", "virtfs", "-vnc", "-spice"):
            self.assertNotIn(bad, text)
        self.assertIs(check_no_network(argv), argv)

    def test_the_guard_refuses_every_way_to_a_network(self):
        good = command()
        for extra in (["-netdev", "user,id=n0"], ["-net", "nic"], ["--net", "user"], ["-nic", "user"],
                      ["--nic", "tap"], ["-device", "virtio-net-pci"], ["-device", "e1000,netdev=n0"],
                      ["-virtfs", "local,path=/"], ["-vnc", ":0"], ["-spice", "port=5900"],
                      ["-chardev", "socket,id=x,host=0.0.0.0,port=4444,server=on"],
                      ["-drive", "file=x,user,hostfwd=tcp::22-:22"], ["-readconfig", "/tmp/net.cfg"],
                      ["-netdev", "bridge,id=b"], ["-device", "usb-net"]):
            with self.subTest(extra=extra), self.assertRaises(CtlError) as caught:
                check_no_network(good + extra)
            self.assertEqual(caught.exception.code, "NETWORK_REFUSED")
        without = list(good)
        del without[without.index("-nodefaults")]
        with self.assertRaises(CtlError):
            check_no_network(without)
        i = good.index("-nic")
        with self.assertRaises(CtlError):
            check_no_network(good[:i] + good[i + 2:])  # no "-nic none" at all
        with self.assertRaises(CtlError):
            check_no_network(good[:i + 1])  # "-nic" as the last word

    def test_qemu_command_always_goes_through_the_guard(self):
        with self.assertRaises(CtlError):
            command(efi_vars=Path("/r/netdev/vars"))


class NamesAndParsingTest(Root):
    def test_bad_names_are_refused(self):
        for name in ("../etc", "a/b", "/abs", "Workshop", "a" * 33, "", "-x", "a b", "a;b", "a.b", "a\nb"):
            with self.subTest(name=name):
                self.assertEqual(self.call("status", name)["code"], "INVALID_NAME")
                self.assertEqual(self.call("snapshot", "workshop", name)["code"], "INVALID_NAME")
        self.assertEqual(self.call("status", "a" * 32), {"ok": True, "alive": False})
        self.assertEqual(self.runner.commands, [])

    def test_the_forced_command_is_split_never_given_to_a_shell(self):
        for request in ("status a; rm -rf /", "status a && reboot", "status $(id)", "status `id`",
                        "status a | sh", "info; id", "start w --fresh; id", "status 'unclosed", "",
                        "console w --tail 99999", "console w --tail -1", "start w --network"):
            with self.subTest(request=request):
                reply = self.call("info", environ={"SSH_ORIGINAL_COMMAND": request})  # argv is ignored
                self.assertFalse(reply["ok"])
                self.assertIn(reply["code"], ("BAD_COMMAND", "INVALID_NAME"))
        self.assertEqual(self.runner.commands, [])
        self.assertEqual(self.call(environ={"SSH_ORIGINAL_COMMAND": "status  'w'"}), {"ok": True, "alive": False})

    def test_parse_grammar(self):
        self.assertEqual(parse(["start", "w", "--fresh"]), ("start", ("w",), {"fresh": True, "net": False}))
        self.assertEqual(parse(["console", "w", "--tail", "20"]), ("console", ("w",), {"tail": 20}))
        self.assertEqual(parse(["drop-snapshot", "w", "s1"]), ("drop-snapshot", ("w", "s1"), {}))
        with self.assertRaises(CtlError):
            parse(["start", "w", "--fresh", "--fresh"])

    def test_info(self):
        # M42: two new keys; the version the live daemon checks stays 1
        self.assertEqual(self.call("info"), {"ok": True, "arch": "x86_64", "golden": True, "version": 1,
                                             "net": {"golden": False, "proxy": "absent"}, "features": ["net"]})


class LifecycleTest(Root):
    def test_fresh_start_makes_an_overlay_and_stop_removes_it(self):
        reply = self.call("start", "workshop", "--fresh")
        self.assertEqual(reply, {"ok": True, "cid": 100, "cpus": 4, "memory_mb": 4096})
        create, qemu = self.runner.commands
        overlay = self.root / "work" / "workshop.qcow2"
        self.assertEqual(create, ["qemu-img", "create", "-q", "-f", "qcow2", "-b",
                                  str(self.root / "images" / "golden.qcow2"), "-F", "qcow2", str(overlay)])
        check_no_network(qemu)
        self.assertIn(f"file={overlay},if=virtio,format=qcow2,cache=none", qemu)
        self.assertEqual(self.call("status", "workshop"), {"ok": True, "alive": True})
        self.assertEqual(self.call("start", "workshop")["code"], "RUNNING")
        self.assertEqual(self.call("start", "other")["cid"], 101)  # one cid per running VM
        self.assertEqual(self.call("stop", "workshop"), {"ok": True})
        self.assertEqual(self.runner.signals[0][1], signal.SIGTERM)
        self.assertFalse(overlay.exists())
        self.assertEqual(self.call("status", "workshop"), {"ok": True, "alive": False})
        self.assertEqual(self.call("stop", "workshop"), {"ok": True})  # stopping twice is fine

    def test_start_needs_the_golden_image(self):
        (self.root / "images" / "golden.qcow2").unlink()
        self.assertEqual(self.call("start", "workshop", "--fresh")["code"], "NO_GOLDEN")
        self.assertEqual(self.call("info")["golden"], False)

    def test_console_tails_the_log(self):
        (self.root / "run").mkdir()
        (self.root / "run" / "w.console.log").write_text("".join(f"line {i}\n" for i in range(100)))
        self.assertEqual(self.call("console", "w", "--tail", "2")["text"], "line 98\nline 99")
        self.assertEqual(self.call("console", "nobody")["text"], "")


class SnapshotTest(Root):
    def persistent(self):
        self.call("start", "w")
        (self.root / "work" / "w.qcow2").write_bytes(b"disk v1")

    def test_a_running_vm_is_held_for_its_snapshot(self):
        # 12-13 (review): the workshop's fresh overlay is gone once it stops, so it is copied while qemu is held
        self.persistent()
        pid = self.ctl._pid("w")
        self.assertEqual(self.call("snapshot", "w", "s0"), {"ok": True, "dropped": []})
        self.assertEqual(self.runner.signals, [(pid, signal.SIGSTOP), (pid, signal.SIGCONT)])
        self.assertEqual((self.root / "snapshots" / "w" / "s0.qcow2").read_bytes(), b"disk v1")
        self.assertTrue(self.ctl.alive("w"))
        self.call("stop", "w")
        self.assertTrue((self.root / "work" / "w.qcow2").exists())  # not a fresh boot: kept
        self.assertEqual(self.call("snapshot", "w", "s1"), {"ok": True, "dropped": []})
        self.assertEqual(len(self.runner.signals), 3)  # a stopped VM is not signalled
        meta = json.loads((self.root / "snapshots" / "w" / "s1.json").read_text())
        self.assertEqual((meta["host"], meta["arch"]), ("g16", "x86_64"))
        self.assertIn("made", meta)

    def test_at_most_five_are_kept(self):
        self.persistent()
        self.call("stop", "w")
        clock = iter(range(1000, 2000))
        with mock.patch("aether.vm.vmctl.time.time", lambda: next(clock)):
            for i in range(7):
                reply = self.call("snapshot", "w", f"s{i}")
        self.assertEqual(reply["dropped"], ["s1"])
        self.assertEqual(self.call("snapshots", "w")["names"], ["s2", "s3", "s4", "s5", "s6"])
        self.assertEqual(self.call("drop-snapshot", "w", "s2"), {"ok": True})
        self.assertEqual(len(self.call("snapshots", "w")["names"]), 4)

    def test_restore_brings_the_disk_back_and_refuses_another_host_or_arch(self):
        self.persistent()
        self.call("stop", "w")
        self.call("snapshot", "w", "s1")
        (self.root / "work" / "w.qcow2").write_bytes(b"disk v2")
        self.assertEqual(self.call("restore", "w", "s1", ctl=self.make(host="mac"))["code"], "WRONG_HOST")
        self.assertEqual(self.call("restore", "w", "s1", ctl=self.make(arch="arm64"))["code"], "WRONG_HOST")
        self.assertEqual((self.root / "work" / "w.qcow2").read_bytes(), b"disk v2")
        self.assertEqual(self.call("restore", "w", "nope")["code"], "NOT_FOUND")
        self.assertEqual(self.call("restore", "w", "s1"), {"ok": True})
        self.assertEqual((self.root / "work" / "w.qcow2").read_bytes(), b"disk v1")

    def test_restore_refuses_a_snapshot_without_a_record_or_on_another_golden(self):
        self.persistent()
        self.call("stop", "w")
        self.call("snapshot", "w", "s1")
        golden = self.root / "images" / "golden.qcow2"
        golden.write_bytes(b"a newer golden image")
        self.assertEqual(self.call("restore", "w", "s1")["code"], "GOLDEN_CHANGED")
        (self.root / "snapshots" / "w" / "s1.json").unlink()
        self.assertEqual(self.call("restore", "w", "s1")["code"], "WRONG_HOST")


class BridgeTest(Root):
    def test_bridge_needs_a_running_vm_and_prints_no_json(self):
        out = io.StringIO()
        with mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(main(["bridge", "w"], environ={}, ctl=self.ctl, out=out), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("NOT_RUNNING", err.getvalue())

    def test_pump_moves_bytes_both_ways_until_a_side_closes(self):
        ours, agent = socket.socketpair()
        in_read, in_write = os.pipe()
        out_read, out_write = os.pipe()
        os.write(in_write, b'{"id":1,"op":"ping"}\n')
        agent.sendall(b'{"id":1,"ok":true,"value":"pong"}\n')
        agent.shutdown(socket.SHUT_WR)
        try:
            pump(in_read, out_write, ours)
            self.assertEqual(agent.recv(100), b'{"id":1,"op":"ping"}\n')
            os.close(out_write)
            self.assertEqual(os.read(out_read, 100), b'{"id":1,"ok":true,"value":"pong"}\n')
        finally:
            for fd in (in_read, in_write, out_read):
                os.close(fd)
            ours.close()
            agent.close()


class ImageTest(unittest.TestCase):
    def test_verify_image_checks_the_sha512(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "debian.tar.xz"
            path.write_bytes(b"image bytes" * 1000)
            right = hashlib.sha512(path.read_bytes()).hexdigest()
            verify_image(path, right)
            verify_image(path, right.upper())
            for wrong in ("0" * 128, None, ""):
                with self.subTest(wrong=wrong), self.assertRaises(VMError) as caught:
                    verify_image(path, wrong)
                self.assertEqual(caught.exception.code, "BAD_IMAGE")
            with self.assertRaises(VMError):
                verify_image(Path(tmp) / "missing", right)

    def test_both_images_are_pinned_to_one_dated_build(self):
        # 12-13 step 6: the amd64 image is a dated build (never the rolling "latest"), its hash pinned
        for arch in ("arm64", "x86_64"):
            self.assertRegex(IMAGES[arch]["sha512"], r"^[0-9a-f]{128}$")
        self.assertRegex(IMAGES["x86_64"]["file"], r"^debian-13-nocloud-amd64-\d{8}-\d+\.tar\.xz$")

    def test_provision_checks_the_archive_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout", io.StringIO()) as said:
            image = Path(tmp) / "disk.raw"
            provision.check_image(image, "arm64")  # the Mac's image without its archive: only a warning
            self.assertEqual(said.getvalue().count("warning"), 1)
            with mock.patch.dict(IMAGES, {"x86_64": {**IMAGES["x86_64"], "sha512": None}}), \
                    self.assertRaises(VMError) as caught:  # 12-13 (review): no pinned hash is no image
                provision.check_image(image, "x86_64")
            self.assertEqual(caught.exception.code, "BAD_IMAGE")
            with mock.patch.dict(IMAGES, {"x86_64": {**IMAGES["x86_64"], "sha512": "0" * 128}}):
                with self.assertRaises(VMError) as caught:  # nor is a missing archive, off the Mac
                    provision.check_image(image, "x86_64")
            self.assertEqual(caught.exception.code, "BAD_IMAGE")
            (Path(tmp) / IMAGES["arm64"]["file"]).write_bytes(b"not the image")
            with self.assertRaises(VMError) as caught:
                provision.check_image(image, "arm64")
            self.assertEqual(caught.exception.code, "BAD_IMAGE")

    def test_the_raw_disk_is_checked_against_the_archive(self):
        # 12-13 (review): the archive's hash covers the archive; the clone is made from the raw disk
        import tarfile
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout", io.StringIO()):
            tmp = Path(tmp)
            (tmp / "src").mkdir()
            (tmp / "src" / "disk.raw").write_bytes(b"debian disk" * 1000)
            archive = tmp / "debian.tar.xz"
            with tarfile.open(archive, "w:xz") as tar:
                tar.add(tmp / "src" / "disk.raw", arcname="disk.raw")
            image = tmp / "disk.raw"
            image.write_bytes(b"debian disk" * 1000)
            verify_extracted(image, archive, "disk.raw")
            entry = {"file": archive.name, "raw": "disk.raw",
                     "sha512": hashlib.sha512(archive.read_bytes()).hexdigest()}
            with mock.patch.dict(IMAGES, {"x86_64": entry}):
                provision.check_image(image, "x86_64")
                image.write_bytes(b"a replaced disk")
                with self.assertRaises(VMError) as caught:
                    provision.check_image(image, "x86_64")
            self.assertEqual(caught.exception.code, "BAD_IMAGE")
            with self.assertRaises(VMError):
                verify_extracted(image, archive, "no-such-member")

    def test_a_missing_archive_is_bad_image(self):
        with self.assertRaises(VMError) as caught:
            verify_image(Path("/nonexistent/debian.tar.xz"), "0" * 128)
        self.assertEqual(caught.exception.code, "BAD_IMAGE")

    def test_prepare_checks_the_image_before_touching_the_disk(self):
        vm = mock.Mock()
        with mock.patch.object(provision, "check_image", side_effect=VMError("BAD_IMAGE", "x")), \
                mock.patch.object(provision, "clone") as clone:
            with self.assertRaises(VMError):
                provision.prepare(vm, Path("/img/disk.raw"))
        clone.assert_not_called()
        vm.efi.unlink.assert_not_called()


SFDISK = {"partitiontable": {"label": "gpt", "unit": "sectors", "sectorsize": 512, "partitions": [
    {"node": "disk.raw1", "start": 262144, "size": 6000000, "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4"},
    {"node": "disk.raw14", "start": 2048, "size": 6144, "type": "21686148-6449-6E6F-744E-656564454649"},
    {"node": "disk.raw15", "start": 8192, "size": 253952, "type": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"},
]}}


class BootDiskTest(unittest.TestCase):
    def test_linux_boot_disk_uses_sfdisk_and_mtools(self):
        calls = []

        def runner(argv, env=None):
            calls.append((list(argv), env))
            if argv[0] == "mcopy":
                self.assertEqual(Path(argv[4]).read_text(), "grub text")
            return json.dumps(SFDISK) if argv[0] == "sfdisk" else ""

        LinuxBootDisk(runner).write_boot_config(Path("/vm/disk.raw"), "grub text")
        self.assertEqual(calls[0], (["sfdisk", "-J", "/vm/disk.raw"], None))
        offset = 8192 * 512
        for (argv, env), folder in zip(calls[1:], ("debian", "BOOT")):
            self.assertEqual(argv[:4], ["mcopy", "-o", "-i", f"/vm/disk.raw@@{offset}"])
            self.assertEqual(argv[5], f"::/EFI/{folder}/grub.cfg")
            self.assertEqual(env, {"MTOOLS_SKIP_CHECK": "1"})
        self.assertEqual(len(calls), 3)

    def test_a_disk_without_an_efi_partition_is_an_error(self):
        table = {"partitiontable": {"partitions": [SFDISK["partitiontable"]["partitions"][0]]}}
        with self.assertRaises(VMError) as caught:
            LinuxBootDisk(lambda argv, env=None: json.dumps(table)).write_boot_config(Path("/d"), "x")
        self.assertEqual(caught.exception.code, "NO_EFI_PARTITION")

    def test_the_mac_stays_the_default_backend(self):
        self.assertIsInstance(provision.boot_disk, MacBootDisk)
        written = []
        with mock.patch.object(MacBootDisk, "write_boot_config", lambda self, disk, text: written.append(text)), \
                mock.patch.object(provision, "boot_entry", lambda disk: ("6.12.0-1-arm64", "PART-1", "FS-1")), \
                mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(provision.main(["--grub-only", "/vm/disk.raw"]), 0)
        self.assertIsInstance(provision.boot_disk, MacBootDisk)
        self.assertIn("linux ($root)/boot/vmlinuz-6.12.0-1-arm64 root=PARTUUID=PART-1 ro console=tty0 "
                      "console=hvc0 systemd.firstboot=off", written[0])
        self.assertIn("search.fs_uuid FS-1 root", written[0])

    def test_the_qemu_backend_never_touches_the_mac_vm(self):
        try:
            with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout", io.StringIO()), \
                    mock.patch.object(provision, "vm_dir") as vm_dir:
                # no verified archive in the temporary folders: it stops before any boot
                self.assertEqual(provision.main(["--backend", "qemu", "--dir", tmp, "--image", f"{tmp}/disk.raw"]), 1)
                vm_dir.assert_not_called()
            self.assertIsInstance(provision.boot_disk, LinuxBootDisk)
        finally:
            provision.boot_disk = MacBootDisk()


# ---------------------------------------------------------------------- 12-13: from the review of step 1


class MoreNamesTest(Root):
    BAD = ("../x", "a/b", "Workshop", "a" * 33, "-x", "a.b", "a\n", "w\n")  # "$" would let "w\n" through

    def test_every_verb_checks_every_name(self):
        for bad in self.BAD:
            for words in (("start", bad), ("start", bad, "--fresh"), ("stop", bad), ("status", bad),
                          ("console", bad), ("console", bad, "--tail", "5"), ("snapshots", bad),
                          ("snapshot", bad, "s1"), ("snapshot", "w", bad), ("drop-snapshot", bad, "s1"),
                          ("drop-snapshot", "w", bad), ("restore", bad, "s1"), ("restore", "w", bad),
                          ("restore", "w", bad, "--check")):
                with self.subTest(words=words):
                    request = " ".join(shlex.quote(w) for w in words)  # a quoted word can carry a newline
                    reply = self.call(environ={"SSH_ORIGINAL_COMMAND": request})
                    self.assertEqual(reply["code"], "INVALID_NAME")
        self.assertEqual(self.runner.commands, [])
        self.assertFalse(any("\n" in p.name for p in self.root.glob("**/*")))

    def test_bridge_checks_its_name_too(self):
        out = io.StringIO()
        with mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(main(["bridge", "../x"], environ={}, ctl=self.ctl, out=out), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("INVALID_NAME", err.getvalue())


class MoreRestoreTest(Root):
    def test_restore_refuses_a_running_vm_and_leaves_its_disk(self):
        self.call("start", "w")
        (self.root / "work" / "w.qcow2").write_bytes(b"disk v1")
        self.call("stop", "w")
        self.call("snapshot", "w", "s1")
        self.call("start", "w")
        (self.root / "work" / "w.qcow2").write_bytes(b"disk v2, in use")
        self.assertEqual(self.call("restore", "w", "s1")["code"], "RUNNING")
        self.assertEqual(self.call("restore", "w", "s1", "--check"), {"ok": True})  # would restore once stopped
        self.assertEqual(self.call("restore", "w", "nope", "--check")["code"], "NOT_FOUND")
        self.assertEqual(self.call("restore", "w", "s1", "--check", ctl=self.make(host="mac"))["code"],
                         "WRONG_HOST")
        self.assertEqual((self.root / "work" / "w.qcow2").read_bytes(), b"disk v2, in use")

    def test_a_restored_disk_is_booted_not_replaced(self):
        self.call("start", "w", "--fresh")
        self.call("stop", "w")
        self.call("start", "w")
        (self.root / "work" / "w.qcow2").write_bytes(b"disk v1")
        self.call("stop", "w")
        self.call("snapshot", "w", "s1")
        self.call("restore", "w", "s1")
        self.call("start", "w")
        self.call("stop", "w")
        self.assertEqual((self.root / "work" / "w.qcow2").read_bytes(), b"disk v1")


class MoreNetworkTest(unittest.TestCase):
    def test_each_forbidden_form_is_refused_on_its_own(self):
        good = command()
        for extra in (["-netdev", "socket,id=n,listen=:1234"], ["-serial", "tcp:10.0.0.1:4444"],
                      ["-serial", "udp:10.0.0.1:4444"], ["-monitor", "telnet:0:4444,server"],
                      ["-device", "rtl8139"], ["-device", "vmxnet3"], ["-device", "ne2k_pci"],
                      ["-device", "pcnet"], ["-device", "i82559er"], ["-device", "e1000e"],
                      ["-NIC", "user"], ["-nic", "None"], ["--netdev", "user,id=n"],
                      # 12-13 (review): what the denylist alone let through
                      ["-chardev", "socket,id=x,path=/var/run/some-service.sock"],
                      ["-chardev", "socket,id=x,path=/r/run/x.sock,server=off"],
                      ["-chardev", "socket,id=x,fd=3,server=on"], ["-add-fd", "fd=3,set=1"],
                      ["-device", "vhost-user-fs-pci,chardev=x"], ["-object", "filter-dump,id=f,file=/x"],
                      ["-device", "igb"], ["-device", "tulip"], ["-device", "rocker"],
                      ["-drive", "file=nbd://10.0.0.1/disk,if=virtio"], ["-serial", "file:/tmp/x"],
                      ["-machine", "q35,accel=kvm,memory-backend=m"], ["-qmp", "unix:/tmp/q,server"]):
            with self.subTest(extra=extra), self.assertRaises(CtlError) as caught:
                check_no_network(good + extra)
            self.assertEqual(caught.exception.code, "NETWORK_REFUSED")

    def test_nothing_may_come_before_qemu_but_taskset(self):
        good = command()
        for prefix in (["sh", "-c"], ["taskset", "-c", "1;id"], ["env", "X=1"]):
            with self.subTest(prefix=prefix), self.assertRaises(CtlError):
                check_no_network(prefix + good[3:])
        check_no_network(good[3:])


class ConsoleCapTest(Root):
    def test_the_console_log_is_cut_past_the_cap(self):
        log = self.root / "run" / "w.console.log"
        log.parent.mkdir()
        log.write_bytes(b"x" * (vmctl.CONSOLE_CAP + 10) + b"\nthe newest line\n")
        self.call("status", "w")
        self.assertEqual(log.stat().st_size, vmctl.CONSOLE_KEEP)
        self.assertTrue(log.read_bytes().endswith(b"the newest line\n"))
        self.assertIn("the newest line", self.call("console", "w")["text"])

    def test_each_boot_starts_a_new_log(self):
        log = self.root / "run" / "w.console.log"
        log.parent.mkdir()
        log.write_text("the last boot\n")
        self.call("start", "w", "--fresh")
        self.assertFalse(log.exists())
        qemu = self.runner.commands[-1]
        self.assertIn("logappend=on", qemu[qemu.index("-chardev") + 1])


class InstallTest(Root):
    def test_a_writable_install_is_refused(self):
        script = self.root / "aether-vmctl"
        script.write_text("#!/usr/bin/python3 -I\n")
        with self.assertRaises(CtlError) as caught:  # a temporary root is ours to write: refused
            check_install(self.ctl, script)
        self.assertEqual(caught.exception.code, "INSECURE_INSTALL")
        with mock.patch.object(vmctl.os, "access", return_value=False):
            check_install(self.ctl, script)
            with mock.patch.object(vmctl.os, "geteuid", return_value=0), self.assertRaises(CtlError):
                check_install(self.ctl, script)

    def test_a_real_run_checks_the_install(self):
        out = io.StringIO()
        with mock.patch.object(vmctl, "check_install", side_effect=CtlError("INSECURE_INSTALL", "x")), \
                mock.patch.dict(os.environ, {"AETHER_VMCTL_ROOT": str(self.root)}):
            self.assertEqual(main(["info"], environ={}, out=out), 1)
        self.assertEqual(json.loads(out.getvalue())["code"], "INSECURE_INSTALL")

    def test_it_runs_isolated(self):
        first = Path(vmctl.__file__).read_text().splitlines()[0]
        self.assertEqual(first, "#!/usr/bin/python3 -I")


class RealRunnerTest(unittest.TestCase):
    def test_run_never_uses_a_shell(self):
        self.assertEqual(Runner().run(["echo", "$(id)", ";", "x"]), "$(id) ; x\n")
        with mock.patch.object(vmctl.subprocess, "run", wraps=subprocess.run) as run:
            Runner().run(["true"])
        self.assertIsInstance(run.call_args.args[0], list)
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_qemu_outlives_the_ssh_session(self):
        process = mock.Mock(pid=4242)
        process.wait.side_effect = subprocess.TimeoutExpired("qemu", 1.0)
        with mock.patch.object(vmctl.subprocess, "Popen", return_value=process) as popen, \
                mock.patch("builtins.open", mock.mock_open()):
            self.assertEqual(Runner().spawn(["qemu"], Path("/nowhere/log")), 4242)
        kwargs = popen.call_args.kwargs
        self.assertTrue(kwargs["start_new_session"])
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
