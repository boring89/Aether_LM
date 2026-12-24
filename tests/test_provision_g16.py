"""Provisioning the G16's golden image under QEMU (12-13, docs/vm-g16-plan.md step 7)."""

from __future__ import annotations

import base64
import shutil
import sys
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aether.vm import provision
from aether.vm.images import IMAGES
from aether.vm.machine import VMError


class ConsoleVM:
    """The console side of a VM: records what provisioning typed."""

    def __init__(self, directory: Path):
        self.dir = directory
        self.disk = directory / "disk.raw"
        self.efi = directory / "efi.vars"
        self.commands: list[str] = []
        self.starts: list[bool] = []
        self.sent: list[str] = []
        self.process = SimpleNamespace(wait=lambda timeout=None: 0)

    def start(self, network=False):
        self.starts.append(network)

    def stop(self):
        pass

    def send(self, text):
        self.sent.append(text)

    def run(self, command, timeout=120):
        self.commands.append(command)
        if command.startswith("dpkg-query"):  # a late prompt glued to the first line, a kernel line between
            return 0, ("root@aether-world:~# PKG adduser 3.152\r\nPKG frotz 2.54+dfsg-1\r\n"
                       "[  12.3] random: crng init done\r\nPKG stockfish 17-1\r\nPKG half-removed \r\n")
        return 0, ""


class QemuCommandTest(unittest.TestCase):
    def command(self, network):
        return provision.qemu_provision_command(Path("/b/disk.raw"), Path("/b/efi.vars"), cpus=4, memory_mb=4096,
                                                network=network)

    def test_no_network_unless_the_provisioning_boot(self):
        quiet = self.command(False)
        self.assertIn("-nodefaults", quiet)
        self.assertEqual(quiet[quiet.index("-nic") + 1], "none")
        self.assertEqual(quiet.count("-nic"), 1)
        self.assertFalse(any("user," in word or "tap" in word or "bridge" in word for word in quiet))

    def test_the_networked_boot_is_user_mode_nat_only(self):
        loud = self.command(True)
        self.assertEqual(loud[loud.index("-nic") + 1], "user,model=virtio-net-pci")
        self.assertFalse(any(word.startswith(("tap", "bridge")) or "hostfwd" in word or "netdev" in word
                             for word in loud))

    def test_it_runs_on_the_efficiency_cores_with_the_console_on_stdio(self):
        command = self.command(False)
        self.assertEqual(command[:4], ["taskset", "-c", "12-19", "qemu-system-x86_64"])
        self.assertIn("stdio,id=con,signal=off", command)
        self.assertIn("virtconsole,chardev=con", command)
        self.assertIn(f"if=pflash,format=raw,readonly=on,file={provision.OVMF_CODE}", command)
        self.assertIn("-sandbox", command)


class QemuVMTest(unittest.TestCase):
    def test_a_fresh_efi_store_is_copied_only_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            vars_ = tmp / "OVMF_VARS.fd"
            vars_.write_bytes(b"vars")
            vm = provision.QemuVM(tmp / "build", ovmf_vars=str(vars_))
            vm.dir.mkdir()
            command = vm.host_command(network=False)
            self.assertEqual(vm.efi.read_bytes(), b"vars")
            self.assertIn(f"file={vm.disk},if=virtio,format=raw", command)
            vm.efi.write_bytes(b"booted once")
            vm.host_command(network=False)
            self.assertEqual(vm.efi.read_bytes(), b"booted once")

    def test_a_failed_command_does_not_keep_the_disk_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = provision.QemuVM(Path(tmp), ovmf_vars=str(Path(tmp) / "missing.fd"))
            vm.disk.write_bytes(b"")
            with self.assertRaises(FileNotFoundError):
                vm.start()
            self.assertIsNone(vm._disk_lock)
            self.assertIsNone(vm.process)


class BootEntryTest(unittest.TestCase):
    def test_a_line_split_between_two_chunks_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            disk = Path(tmp) / "disk.raw"
            disk.write_bytes(b"\0" * 1000 + b"search.fs_uuid 1234-ABCD root\n" + b"\0" * 37
                             + b"linux\t/boot/vmlinuz-6.12.57+deb13-amd64 root=PARTUUID=aa-bb ro console=tty0\n"
                             + b"\0" * 500)
            self.assertEqual(provision.boot_entry(disk, chunk=64), ("6.12.57+deb13-amd64", "aa-bb", "1234-ABCD"))

    def test_no_entry_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            disk = Path(tmp) / "disk.raw"
            disk.write_bytes(b"\0" * 300)
            with self.assertRaises(VMError) as caught:
                provision.boot_entry(disk, chunk=64)
            self.assertEqual(caught.exception.code, "NO_BOOT_ENTRY")


class PutBytesTest(unittest.TestCase):
    def test_the_guest_checks_what_it_decoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = ConsoleVM(Path(tmp))
            data = bytes(range(256)) * 5
            provision.put_bytes(vm, "/srv/world/games/Advent.z5", data)
            pieces = [c.split("'")[3] for c in vm.commands if c.startswith("printf")]
            self.assertTrue(all(len(p) <= 512 for p in pieces))
            self.assertEqual(base64.b64decode("".join(pieces)), data)
            self.assertIn(f"echo '{hashlib.sha256(data).hexdigest()}  /srv/world/games/Advent.z5' | sha256sum -c",
                          vm.commands[-1])

    def test_only_plain_paths(self):
        vm = ConsoleVM(Path("/nowhere"))
        for bad in ("/tmp/a b", "/tmp/$(id)", "relative", "/tmp/a;b", "/tmp/a'b"):
            with self.subTest(path=bad), self.assertRaises(VMError):
                provision.put_bytes(vm, bad, b"x")
        self.assertEqual(vm.commands, [])


class ExtractImageTest(unittest.TestCase):
    def test_an_archive_that_does_not_match_is_never_unpacked(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = {**IMAGES["x86_64"]}
            (Path(tmp) / entry["file"]).write_bytes(b"not debian")
            with mock.patch.object(provision, "run_tool") as tool, self.assertRaises(VMError) as caught:
                provision.extract_image(Path(tmp) / "disk.raw", entry)
            self.assertEqual(caught.exception.code, "BAD_IMAGE")
            tool.assert_not_called()

    def test_a_verified_archive_is_unpacked_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "debian-13-nocloud-amd64-20990101-1.tar.xz"
            archive.write_bytes(b"pretend archive")
            entry = {"file": archive.name, "raw": "disk.raw", "sha512": hashlib.sha512(b"pretend archive").hexdigest()}
            with mock.patch.object(provision, "run_tool") as tool:
                provision.extract_image(Path(tmp) / "disk.raw", entry)
                self.assertEqual(tool.call_args[0][0], ["tar", "--sparse", "-xJf", str(archive), "-C", tmp, "disk.raw"])
                (Path(tmp) / "disk.raw").write_bytes(b"")
                provision.extract_image(Path(tmp) / "disk.raw", entry)
                self.assertEqual(tool.call_count, 1)

    def test_the_download_folder_is_named_after_the_pinned_build(self):
        self.assertEqual(provision.download_dir(IMAGES["x86_64"]).name, "20261209-2687")


class FinishOnTheG16Test(unittest.TestCase):
    def test_games_packages_and_an_agent_without_vsock(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            games = tmp / "games"
            games.mkdir()
            (games / "Advent.z5").write_bytes(b"zcode" * 10)
            (games / "bad name.z5").write_bytes(b"skipped")
            vm = ConsoleVM(tmp)
            with mock.patch.object(provision, "firstboot_and_login"), mock.patch.object(provision, "write_grub"), \
                    mock.patch.object(provision, "say"):
                code = provision.finish(vm, tmp, 350, packages=provision.PACKAGES + provision.GAME_PACKAGES,
                                        games=games, agent_on_vsock=False)
            self.assertEqual(code, 0)
            self.assertEqual(vm.starts, [True])
            install = next(c for c in vm.commands if c.startswith("apt-get install -y"))
            self.assertIn("frotz stockfish", install)
            started = next(c for c in vm.commands if c.startswith("systemctl start"))
            self.assertNotIn("aether-agent", started)
            self.assertTrue(any("is-enabled -q aether-agent.service" in c for c in vm.commands))
            self.assertTrue(any("/srv/world/games/Advent.z5" in c for c in vm.commands))
            self.assertFalse(any("bad name" in c for c in vm.commands))
            self.assertTrue(any("chown -R aether:aether /srv/world/games" in c for c in vm.commands))
            self.assertEqual((tmp / "packages.txt").read_text(), "adduser 3.152\nfrotz 2.54+dfsg-1\nstockfish 17-1\n")
            self.assertIn("passwd -l root", vm.commands[-1])
            self.assertTrue((tmp / "provisioned").exists())

    def test_the_mac_path_still_checks_the_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = ConsoleVM(Path(tmp))
            with mock.patch.object(provision, "firstboot_and_login"), mock.patch.object(provision, "write_grub"), \
                    mock.patch.object(provision, "say"):
                self.assertEqual(provision.finish(vm, Path(tmp), 500), 0)
            started = next(c for c in vm.commands if c.startswith("systemctl start"))
            self.assertIn("aether-agent.service", started)
            install = next(c for c in vm.commands if c.startswith("apt-get install -y"))
            self.assertNotIn("frotz", install)


class LongConsoleTest(unittest.TestCase):
    """12-13 (review): copying 2.9 MB of story files is ~5,700 commands; the console text is cut to its newest
    part, and run() must keep finding its token after that."""

    def make(self, keep):
        from aether.vm.machine import VirtualMachine
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        vm = VirtualMachine(Path(tmp.name))
        vm.CONSOLE_KEEP = keep

        class Shell:  # a guest shell with echo off: the status line, then the next prompt
            def write(self, data):
                command = data.decode()
                token = command.rsplit("echo ", 1)[1].split("$?")[0]
                out = "PKG frotz 2.54\r\n" if command.startswith("dpkg-query") else ""
                vm._append_console(f"{out}{token}0{token}\r\nroot@aether-world:~# ")

            def flush(self):
                pass

        vm.process = SimpleNamespace(poll=lambda: None, stdin=Shell())
        return vm

    def test_thousands_of_commands_past_the_cap(self):
        vm = self.make(keep=2000)
        vm._append_console("x" * 1990)  # a boot log that nearly fills it
        for i in range(4500):
            self.assertEqual(vm.run(f"printf '%s' 'chunk{i}' >> /tmp/aether.b64", timeout=2)[0], 0)
        self.assertEqual(vm.run("dpkg-query -W", timeout=2), (0, "PKG frotz 2.54\r\n"))
        self.assertLessEqual(len(vm._console_text), 2000)
        self.assertGreater(vm._console_dropped, 100_000)
        self.assertEqual(vm.mark(), vm._console_dropped + len(vm._console_text))

    def test_a_match_reports_absolute_positions(self):
        vm = self.make(keep=50)
        vm._append_console("a" * 120 + "login: ")
        match = vm.expect("login: ", timeout=1, since=100)
        self.assertEqual((match.start(), match.end()), (120, 127))
        with self.assertRaises(VMError):  # nothing new after it
            vm.expect("login: ", timeout=0.2, since=match.end())


class MainQemuTest(unittest.TestCase):
    def test_it_never_runs_as_root(self):
        with mock.patch("os.geteuid", return_value=0), mock.patch.object(provision, "say") as said, \
                mock.patch.object(provision, "QemuVM") as made, mock.patch.object(provision, "boot_disk"):
            self.assertEqual(provision.main(["--backend", "qemu", "--dry-run"]), 1)
        made.assert_not_called()
        self.assertIn("not root", said.call_args[0][0])

    def test_the_golden_image_and_its_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            games = tmp / "games"
            games.mkdir()
            (games / "Advent.z5").write_bytes(b"zcode")
            (games / "bad name.z5").write_bytes(b"never copied")
            (games / ".DS_Store").write_bytes(b"mac")
            (tmp / "packages.txt").write_text("frotz 2.54\n")
            vm = ConsoleVM(tmp)

            def tool(argv, env=None):
                if argv[:2] == ["qemu-img", "convert"]:
                    Path(argv[-1]).write_bytes(b"qcow2")
                    return ""
                return {"qemu-system-x86_64": "QEMU emulator version 10.2.1\nCopyright", "dpkg-query": "2025.11-3"}[argv[0]]

            with mock.patch.object(provision, "run_tool", side_effect=tool), mock.patch.object(provision, "say"):
                golden = provision.make_golden(vm, tmp, IMAGES["x86_64"], games)
            manifest = json.loads((tmp / "golden.json").read_text())
            self.assertEqual(golden, tmp / "golden.qcow2")
            self.assertEqual(manifest["golden_sha256"], hashlib.sha256(b"qcow2").hexdigest())
            self.assertEqual(manifest["image"]["sha512"], IMAGES["x86_64"]["sha512"])
            self.assertEqual(manifest["games"], {"Advent.z5": hashlib.sha256(b"zcode").hexdigest()})
            self.assertEqual(manifest["packages"], ["frotz 2.54"])
            self.assertEqual((manifest["qemu"], manifest["ovmf"]), ("QEMU emulator version 10.2.1", "2025.11-3"))
            self.assertEqual(manifest["agent_sha256"], hashlib.sha256(provision.AGENT.read_bytes()).hexdigest())


class AddToGoldenTest(unittest.TestCase):
    """12-23 (M55): the games added to the installed golden image, without downloading the base again."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.images = self.tmp / "images"
        self.images.mkdir()
        (self.images / "golden.qcow2").write_bytes(b"old golden")
        (self.images / "golden.json").write_text(json.dumps({
            "golden_sha256": hashlib.sha256(b"old golden").hexdigest(), "packages": ["frotz 2.54"],
            "image": {"file": "debian.tar.xz"}}))
        self.build = self.tmp / "build"

    def run_main(self, *extra, sha=None):
        calls = []

        def tool(argv, env=None):
            calls.append(argv[:2])
            if argv[:2] == ["qemu-img", "convert"]:
                Path(argv[-1]).write_bytes(b"new golden" if argv[-1].endswith(".qcow2") else b"raw")
            return ""

        with mock.patch.object(provision, "run_tool", side_effect=tool), mock.patch.object(provision, "say") as said, \
                mock.patch.object(provision, "boot_disk"), mock.patch.object(provision, "QemuVM") as made, \
                mock.patch.object(provision, "boot_once", side_effect=lambda vm: calls.append("boot_once") or True), \
                mock.patch.object(provision, "net_install",
                                  side_effect=lambda vm, pk, mb: calls.append(("install", tuple(pk), mb)) or 0), \
                mock.patch.object(provision, "refresh_agent", side_effect=lambda vm: calls.append("agent") or 0):
            made.return_value.disk = self.build / "disk.raw"
            code = provision.main(["--backend", "qemu", "--add-to-golden", "--dir", str(self.build),
                                   "--images", str(self.images), *extra])
        return code, calls, " ".join(c[0][0] for c in said.call_args_list)

    def test_only_the_added_packages_then_the_agent_then_the_image(self):
        code, calls, said = self.run_main("--install", "frozen-bubble", "supertux", "--max-mb", "500")
        self.assertEqual(code, 0)
        steps = [c for c in calls if not isinstance(c, list)]
        self.assertEqual(steps, ["boot_once", ("install", ("frozen-bubble", "supertux"), 500.0), "boot_once", "agent"])
        manifest = json.loads((self.build / "golden.json").read_text())
        self.assertEqual(manifest["golden_sha256"], hashlib.sha256(b"new golden").hexdigest())
        self.assertEqual(manifest["from_golden_sha256"], hashlib.sha256(b"old golden").hexdigest())
        self.assertEqual(manifest["added_packages"], ["frozen-bubble", "supertux"])
        self.assertEqual(manifest["packages"], ["frotz 2.54"])
        self.assertEqual(manifest["agent_sha256"], hashlib.sha256(provision.AGENT.read_bytes()).hexdigest())
        self.assertFalse((self.build / "disk.raw").exists())
        self.assertIn("sudo install -o root -g root -m 0644", said)
        self.assertIn("golden.json /srv/aether-vm/images/", said)  # 12-24: it named the --images source
        self.assertNotIn(f"{self.images}/", said.split("sudo install")[-1])
        self.assertEqual((self.images / "golden.qcow2").read_bytes(), b"old golden")  # the installed one untouched

    def test_a_golden_that_does_not_match_its_manifest_is_refused(self):
        (self.images / "golden.qcow2").write_bytes(b"tampered")
        code, calls, said = self.run_main("--install", "pingus")
        self.assertEqual(code, 1)
        self.assertNotIn("boot_once", calls)
        self.assertIn("does not match", said)

    def test_over_the_limit_makes_no_image(self):
        with mock.patch.object(provision, "run_tool", return_value=""), mock.patch.object(provision, "say"), \
                mock.patch.object(provision, "boot_disk"), mock.patch.object(provision, "QemuVM"), \
                mock.patch.object(provision, "boot_once", return_value=True), \
                mock.patch.object(provision, "net_install", return_value=2), \
                mock.patch.object(provision, "refresh_agent") as agent:
            code = provision.main(["--backend", "qemu", "--add-to-golden", "--dir", str(self.build),
                                   "--images", str(self.images), "--install", "hedgewars"])
        self.assertEqual(code, 1)
        agent.assert_not_called()
        self.assertFalse((self.build / "golden.qcow2").exists())

    def test_never_as_root(self):
        with mock.patch("os.geteuid", return_value=0):
            code, calls, said = self.run_main("--install", "pingus")
        self.assertEqual(code, 1)
        self.assertIn("not root", said)


if __name__ == "__main__":
    unittest.main()


class BrowserImageTest(unittest.TestCase):
    """12-20 (M54): golden-net with Firefox ESR, locked to the proxy and its CA."""

    def test_the_download_size_is_read_in_mb(self):
        from aether.vm import provision as pv
        self.assertAlmostEqual(pv.download_size_mb("Need to get 71.2 MB of archives."), 71.2)
        self.assertAlmostEqual(pv.download_size_mb("Need to get 512 kB of archives."), 0.5)
        self.assertAlmostEqual(pv.download_size_mb("Need to get 1,024 MB of archives."), 1024)
        self.assertEqual(pv.download_size_mb("0 upgraded, 0 newly installed"), 0.0)

    def test_firefox_is_locked_to_the_proxy_and_the_ca(self):
        import json
        from aether.vm import provision as pv
        policies = json.loads(pv.FIREFOX_POLICIES)["policies"]
        self.assertEqual(policies["Proxy"]["HTTPProxy"], "127.0.0.1:3128")
        self.assertTrue(policies["Proxy"]["Locked"])
        self.assertEqual(policies["Proxy"]["Passthrough"], "")
        self.assertEqual(policies["Certificates"]["Install"], [pv.NET_CA_PATH])
        self.assertFalse(policies["DNSOverHTTPS"]["Enabled"])
        for off in ("DisableTelemetry", "DisableAppUpdate", "DisableFirefoxAccounts"):
            self.assertTrue(policies[off])
        self.assertFalse(policies["PasswordManagerEnabled"])
        self.assertEqual(policies["ExtensionSettings"]["*"]["installation_mode"], "blocked")
        self.assertIn("firefox-esr", pv.BROWSER_PACKAGES)

    def test_the_browser_gets_a_silent_sound_card_that_keeps_real_time(self):
        """12-21 (M54 trials 7-8): no card, or ALSA's null device, and YouTube's player errors."""
        from aether.vm import provision as pv
        self.assertEqual(pv.browser_files(["fonts-wqy-microhei"]), {})
        files = pv.browser_files(list(pv.BROWSER_PACKAGES))
        self.assertEqual(files[pv.SOUND_MODULES_PATH], "snd-dummy\n")
        self.assertIn(pv.FIREFOX_POLICIES_PATH, files)
        ran, put = [], {}

        class FakeVM:
            disk = Path("/nonexistent")
            process = type("P", (), {"wait": lambda self, t=None: 0})()

            def start(self, **kw):
                pass

            def send(self, text):
                ran.append(("send", text))

            def stop(self):
                pass

        def fake_check(vm, command, timeout=600):
            ran.append(command)
            return "Need to get 1 MB of archives." if "--assume-no" in command else ""

        with mock.patch.object(pv, "write_grub"), mock.patch.object(pv, "firstboot_and_login"), \
                mock.patch.object(pv, "check", fake_check), \
                mock.patch.object(pv, "put_file", lambda vm, path, text: put.__setitem__(path, text)):
            self.assertEqual(pv.net_install(FakeVM(), list(pv.BROWSER_PACKAGES), 200), 0)
        self.assertEqual(put, files)
        sound = next(c for c in ran if isinstance(c, str) and "snd-dummy" in c)
        self.assertIn("usermod -aG audio aether", sound)
        self.assertIn("test -e /dev/snd/pcmC0D0p", sound)
        self.assertLess(ran.index(sound), ran.index("apt-get clean"))

    def test_bad_package_names_never_boot(self):
        from aether.vm import provision as pv

        class NoVM:
            def start(self, **kw):
                raise AssertionError("booted")
        self.assertEqual(pv.net_install(NoVM(), ["firefox-esr; rm -rf /"], 200), 1)


class SecondBootConsoleTest(unittest.TestCase):
    def test_a_new_boot_never_matches_the_last_boots_login_prompt(self):
        """12-20: --net-image --install boots twice in one VM object; the second login matched the first
        boot's "login:" and typed root before the getty was up."""
        import tempfile
        from aether.vm.machine import VirtualMachine
        from aether.vm.machine import VMError
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        vm = VirtualMachine(directory)
        (directory / "disk.raw").write_bytes(b"")
        vm._append_console("localhost login: root\nroot@localhost:~# ")
        vm.host_command = lambda network: [sys.executable, "-c", "import time; time.sleep(0.3)"]
        vm.start()
        self.addCleanup(vm.stop)
        with self.assertRaises(VMError):
            vm.expect("login: ", timeout=1)
