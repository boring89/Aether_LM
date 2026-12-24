"""Build Aether's VM world from the Debian 13 nocloud image (M8 VM).

    PYTHONPATH=src .venv/bin/python -m aether.vm.provision [--image ~/models/vm/disk.raw] [--max-mb 500]

    # 12-13, on the G16 as ych (docs/vm-g16-plan.md step 7): build images/golden.qcow2 for aether-vmctl
    PYTHONPATH=src python3 -m aether.vm.provision --backend qemu [--dry-run] [--max-mb 350]

    # M42, on the G16 as ych (docs/m42.md §4): golden-net.qcow2 from the installed golden, no network, no download
    PYTHONPATH=src python3 -m aether.vm.provision --backend qemu --net-image --ca /var/lib/aether-net/ca/ca.crt

Steps (the only time the guest has a network):
1. clone the image (APFS copy-on-write) to data/vm/disk.raw and grow it to 6 GB;
2. point grub (on the FAT EFI partition, the only one macOS can write) at the
   virtio console, and for one boot add ``systemd.run="passwd -d root"``, so
   root can log in on the console without any password ever being set;
3. boot with NAT, answer systemd-firstboot, log in on the console;
4. ``apt-get update``, check the download size against ``--max-mb``
   (stop and say so if it is larger), install the desktop packages;
5. add the unprivileged user ``aether``, /srv/world, the guest agent and
   systemd units (Xvfb, openbox, agent), lock root again, power off.
Afterwards the VM always starts without a network device.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .images import IMAGES, verify_extracted, verify_image
from .machine import VirtualMachine, VMError, clone, vm_dir

PACKAGES = ("xvfb", "openbox", "xterm", "mousepad", "xdotool", "imagemagick", "python3", "dbus-x11",
            "fonts-dejavu-core", "cloud-guest-utils")
# M30: the games' interpreters, installed on the Mac later with --install; the G16's image has them from the start
GAME_PACKAGES = ("frotz", "stockfish")
AGENT = Path(__file__).with_name("agent.py")
DISK_GB = 6

UNITS = {
    "aether-xvfb.service": """[Unit]
Description=Aether virtual screen
[Service]
User=aether
ExecStart=/usr/bin/Xvfb :0 -screen 0 1024x768x24 -nolisten tcp
Restart=always
[Install]
WantedBy=multi-user.target
""",
    "aether-desktop.service": """[Unit]
Description=Aether desktop session
After=aether-xvfb.service
Requires=aether-xvfb.service
[Service]
User=aether
Environment=DISPLAY=:0
WorkingDirectory=/srv/world
ExecStartPre=/bin/sleep 2
ExecStart=/usr/bin/dbus-launch --exit-with-session /usr/bin/openbox
Restart=always
[Install]
WantedBy=multi-user.target
""",
    "aether-agent.service": """[Unit]
Description=Aether guest agent (vsock 5000)
After=aether-desktop.service
[Service]
User=aether
Environment=DISPLAY=:0
ExecStart=/usr/bin/python3 /opt/aether/agent.py
Restart=always
[Install]
WantedBy=multi-user.target
""",
}


def say(message: str) -> None:
    print(f"[provision] {message}", flush=True)


def attach(disk: Path) -> str:
    out = subprocess.run(["hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", "-nomount", str(disk)],
                         capture_output=True, text=True, check=True).stdout
    return out.split()[0]


def run_tool(argv: list[str], env: dict | None = None) -> str:
    """Run a host tool; its stdout, or VMError. Tests pass a fake in its place."""
    done = subprocess.run(argv, capture_output=True, text=True, env={**os.environ, **(env or {})})
    if done.returncode != 0:
        raise VMError("COMMAND_FAILED", f"{argv[0]} exited {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout


class BootDisk:
    """Writes grub.cfg into the disk's FAT EFI partition (12-13: one per host, so the G16 can
    provision too). The config goes to both EFI/debian and EFI/BOOT (the removable-media path)."""

    FOLDERS = ("debian", "BOOT")

    def write_boot_config(self, disk: Path, text: str) -> None:
        raise NotImplementedError


class MacBootDisk(BootDisk):
    """macOS: attach the raw disk with hdiutil and mount its EFI partition (s15)."""

    def write_boot_config(self, disk: Path, text: str) -> None:
        device = attach(disk)
        mount = disk.parent / "efi-mount"
        mount.mkdir(exist_ok=True)
        try:
            subprocess.run(["mount", "-t", "msdos", f"{device}s15", str(mount)], check=True, capture_output=True)
            try:
                for folder in self.FOLDERS:
                    (mount / "EFI" / folder / "grub.cfg").write_text(text)
            finally:
                subprocess.run(["umount", str(mount)], check=True, capture_output=True)
        finally:
            subprocess.run(["hdiutil", "detach", device], check=True, capture_output=True)
            mount.rmdir()


EFI_TYPE = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"


class LinuxBootDisk(BootDisk):
    """Linux (the G16), no root: find the EFI partition with sfdisk and write into the FAT
    filesystem in place with mtools (``-i disk@@offset``), so nothing is mounted."""

    def __init__(self, runner=None):
        self.runner = runner or run_tool

    def efi_offset(self, disk: Path) -> int:
        table = json.loads(self.runner(["sfdisk", "-J", str(disk)]))["partitiontable"]
        sector = int(table.get("sectorsize", 512))
        for part in table.get("partitions", []):
            if str(part.get("type", "")).upper() == EFI_TYPE:
                return int(part["start"]) * sector
        raise VMError("NO_EFI_PARTITION", f"no EFI system partition on {disk}")

    def write_boot_config(self, disk: Path, text: str) -> None:
        offset = self.efi_offset(disk)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "grub.cfg"
            source.write_text(text)
            for folder in self.FOLDERS:
                # MTOOLS_SKIP_CHECK: cloud images' FAT geometry does not match what mtools expects
                self.runner(["mcopy", "-o", "-i", f"{disk}@@{offset}", str(source), f"::/EFI/{folder}/grub.cfg"],
                            env={"MTOOLS_SKIP_CHECK": "1"})


BOOT_DISKS = {"mac": MacBootDisk, "qemu": LinuxBootDisk}
ARCH = {"mac": "arm64", "qemu": "x86_64"}
boot_disk: BootDisk = MacBootDisk()  # main() sets it from --backend

# ----------------------------------------------------------------------
# The G16 (12-13, docs/vm-g16-plan.md step 7): the same console-driven provisioning under QEMU, run by
# ych in a build folder. Never through aether-vmctl, which refuses any network: here the one networked
# boot uses QEMU's user-mode NAT (slirp: no tap, no bridge, nothing on the host's LAN interface). The
# result is converted to golden.qcow2, which the user installs into /srv/aether-vm/images with sudo.
# ----------------------------------------------------------------------

OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.fd"
OVMF_VARS = "/usr/share/OVMF/OVMF_VARS_4M.fd"
QEMU_CORES = "12-19"  # the efficiency cores, like aether-vmctl: the model server keeps the performance cores
SANDBOX = "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny"


def qemu_provision_command(disk: Path, efi: Path, *, cpus: int, memory_mb: int, network: bool,
                           ovmf_code: str = OVMF_CODE, cores: str = QEMU_CORES) -> list[str]:
    """qemu with the guest's console (hvc0) on its stdin/stdout, as the Mac host binary has it; a NIC only
    when ``network`` (the one provisioning boot), otherwise none at all."""
    nic = ["-nic", "user,model=virtio-net-pci"] if network else ["-nic", "none"]
    return [
        "taskset", "-c", cores, "qemu-system-x86_64",
        "-name", "aether-provision",
        "-machine", "q35,accel=kvm", "-cpu", "host",
        "-smp", str(int(cpus)), "-m", str(int(memory_mb)),
        "-nodefaults", "-no-user-config", *nic,
        "-display", "none", "-vga", "none",
        "-sandbox", SANDBOX,
        "-drive", f"if=pflash,format=raw,readonly=on,file={ovmf_code}",
        "-drive", f"if=pflash,format=raw,file={efi}",
        "-drive", f"file={disk},if=virtio,format=raw",
        "-device", "virtio-rng-pci",
        "-device", "virtio-serial-pci",
        "-chardev", "stdio,id=con,signal=off",
        "-device", "virtconsole,chardev=con",
    ]


class QemuVM(VirtualMachine):
    """A VirtualMachine whose host process is qemu (the G16's provisioning build). No vsock: ych cannot
    open /dev/vhost-vsock (it belongs to aethervm's kvm group), so the agent is checked by aether-vmctl's
    first boot (step 8), not here."""

    host = "g16-build"

    def __init__(self, directory: Path, *, cpus: int = 4, memory_mb: int = 4096, ovmf_code: str = OVMF_CODE,
                 ovmf_vars: str = OVMF_VARS, cores: str = QEMU_CORES):
        super().__init__(directory, cpus=cpus, memory_mb=memory_mb)
        self.ovmf_code, self.ovmf_vars, self.cores = ovmf_code, ovmf_vars, cores

    def host_command(self, network: bool) -> list[str]:
        if not self.efi.exists():  # a fresh EFI store, as aether-vmctl gives every new overlay
            shutil.copyfile(self.ovmf_vars, self.efi)
        return qemu_provision_command(self.disk, self.efi, cpus=self.cpus, memory_mb=self.memory_mb,
                                      network=network, ovmf_code=self.ovmf_code, cores=self.cores)


KERNEL_LINE = re.compile(rb"linux\t/boot/vmlinuz-(\S+) root=PARTUUID=(\S+) ro")
FS_UUID = re.compile(rb"search\.fs_uuid (\S+) root")


def boot_entry(disk: Path, chunk: int = 64 << 20) -> tuple[str, str, str]:
    """(kernel version, root PARTUUID, /boot filesystem UUID) from Debian's own grub.cfg on the disk.
    12-13: read in chunks (with an overlap, so a line split between two is still found) instead of
    whole: the disk is 6 GB, more than the G16 should hold in memory next to the model."""
    kernel = uuid = None
    overlap = 4096
    tail = b""
    with open(disk, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            data = tail + block
            kernel = kernel or KERNEL_LINE.search(data)
            uuid = uuid or FS_UUID.search(data)
            if kernel and uuid:
                break
            tail = data[-overlap:]
    if not kernel or not uuid:
        raise VMError("NO_BOOT_ENTRY", "cannot find Debian's grub entry on the disk")
    return kernel.group(1).decode(), kernel.group(2).decode(), uuid.group(1).decode()


def grub_config(disk: Path, extra: str = "") -> str:
    version, partuuid, fs_uuid = boot_entry(disk)
    return f"""# Aether: boot straight to Linux with the console on the virtio console (hvc0).
search.fs_uuid {fs_uuid} root
set prefix=($root)'/boot/grub'
set timeout=0
set default=0
menuentry "Debian (Aether)" {{
  linux ($root)/boot/vmlinuz-{version} root=PARTUUID={partuuid} ro console=tty0 console=hvc0 systemd.firstboot=off {extra}
  initrd ($root)/boot/initrd.img-{version}
}}
"""


def write_grub(disk: Path, extra: str = "") -> None:
    boot_disk.write_boot_config(disk, grub_config(disk, extra))


def check_image(image: Path, arch: str = "arm64") -> None:
    """Verify the downloaded archive next to the raw image against its pinned SHA512, then the raw image
    (what is cloned) against the archive's own copy of it (BAD_IMAGE on any mismatch).

    12-13 (review): it fails closed: no pinned hash, or no archive to check against, is BAD_IMAGE. The one
    exception is the Mac's arm64 image without its archive, which only warns, so today's Mac provisioning
    does not start failing because the archive was moved; the G16's (x86_64) never goes on unverified."""
    entry = IMAGES[arch]
    archive = Path(image).parent / entry["file"]
    if not entry["sha512"]:
        raise VMError("BAD_IMAGE", f"no SHA512 pinned for the {arch} image: pin it in images.py first")
    if not archive.is_file():
        if arch != "arm64":
            raise VMError("BAD_IMAGE", f"{archive.name} is not next to {image}; the image cannot be verified")
        say(f"warning: {archive.name} is not next to {image}; the image is not verified")
        return
    verify_image(archive, entry["sha512"])
    say(f"{archive.name}: SHA512 matches the pinned hash; checking {Path(image).name} against it")
    verify_extracted(image, archive, entry["raw"])
    say(f"{Path(image).name} is the archive's {entry['raw']}")


def firstboot_and_login(vm: VirtualMachine, timeout: float = 240) -> None:
    """Answer systemd-firstboot if it asks, then log in as root on the console."""
    deadline = time.monotonic() + timeout
    seen = 0
    while time.monotonic() < deadline:
        match = vm.expect(r"(Press any key to proceed|timezone name or number[^\n]*: |root password[^\n]*: |"
                          r"locale name or number[^\n]*: |keymap name[^\n]*: |hostname[^\n]*: |login: )",
                          timeout=max(1, deadline - time.monotonic()), since=seen)
        seen = match.end()
        prompt = match.group(1)
        if prompt.startswith("login"):
            vm.send("root\n")
            vm.expect(r"root@[^\n]*[#$] ", timeout=30, since=seen)
            vm.run("export TERM=dumb PAGER=cat DEBIAN_FRONTEND=noninteractive; stty -echo cols 200", 20)
            return
        vm.send({"P": "\n", "t": "Asia/Taipei\n", "l": "C.UTF-8\n", "k": "us\n", "h": "aether-world\n"}
                .get(prompt[0], "\n"))
    raise VMError("LOGIN_TIMEOUT", "no login prompt")


GUEST_PATH = re.compile(r"/[A-Za-z0-9._/-]+")
STORY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def stories(games: Path) -> list[Path]:
    """The story files that go into /srv/world/games: plain names only (no dot files, no spaces)."""
    return [p for p in sorted(games.iterdir()) if p.is_file() and STORY_NAME.fullmatch(p.name)]
PACKAGE_LINE = re.compile(r"[a-z0-9][a-z0-9.+-]*(:[a-z0-9]+)? [0-9][A-Za-z0-9.+:~-]*")  # "name version", installed


def put_bytes(vm: VirtualMachine, path: str, data: bytes) -> None:
    """Write a file in the guest through the console: base64 in short lines (a heredoc's terminator
    would share its line with run()'s status echo, and long lines can overflow the tty buffer).
    12-13: the guest checks the SHA256 of what it decoded, so a character lost on the console fails loudly."""
    import base64
    if not GUEST_PATH.fullmatch(path):
        raise VMError("PROVISION_FAILED", f"not a plain guest path: {path!r}")
    encoded = base64.b64encode(data).decode()
    check(vm, "rm -f /tmp/aether.b64")
    for i in range(0, len(encoded), 512):
        check(vm, f"printf '%s' '{encoded[i:i + 512]}' >> /tmp/aether.b64")
    digest = hashlib.sha256(data).hexdigest()
    check(vm, f"base64 -d /tmp/aether.b64 > {path} && rm /tmp/aether.b64 && "
              f"echo '{digest}  {path}' | sha256sum -c --quiet -")


def put_file(vm: VirtualMachine, path: str, text: str) -> None:
    put_bytes(vm, path, text.encode())


def check(vm: VirtualMachine, command: str, timeout: float = 600) -> str:
    status, out = vm.run(command, timeout)
    if status != 0:
        raise VMError("PROVISION_FAILED", f"`{command}` exited {status}:\n{out[-800:]}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--image", type=Path, default=None,
                        help="the raw Debian disk (default: ~/models/vm/disk.raw on the Mac; on the G16 the "
                             "pinned build's disk.raw in ~/aether-vm-download/<serial>, extracted if needed)")
    parser.add_argument("--max-mb", type=float, default=500)
    parser.add_argument("--resume", action="store_true",
                        help="keep the half-provisioned disk (boot 1 done) and redo boot 2")
    parser.add_argument("--update-agent", action="store_true",
                        help="copy a changed agent.py and units into a provisioned VM (no network)")
    parser.add_argument("--install", nargs="+", metavar="PACKAGE",
                        help="install Debian packages in one networked boot (stops over --max-mb), then update the agent")
    parser.add_argument("--repair", action="store_true",
                        help="check and repair the VM's filesystem in one boot (no network, no login)")
    parser.add_argument("--backend", choices=sorted(BOOT_DISKS), default="mac",
                        help="mac: Virtualization.framework (today); qemu: the G16 (Linux, mtools)")
    parser.add_argument("--grub-only", type=Path, metavar="DISK",
                        help="only write Aether's boot entry into DISK's EFI partition, then stop")
    parser.add_argument("--dir", type=Path, default=None, help="qemu: the build folder (default ~/aether-vm-build)")
    parser.add_argument("--games", type=Path, default=None,
                        help="qemu: the story files to put in /srv/world/games (default <dir>/games)")
    parser.add_argument("--dry-run", action="store_true",
                        help="qemu: boot twice without a network (clear root, then log in on the console), "
                             "download nothing, make no golden image")
    parser.add_argument("--net-image", action="store_true",
                        help="qemu (M42): make golden-net.qcow2 from the installed golden image, with the proxy's "
                             "CA and the vsock forwarder; boots without a network and downloads nothing")
    parser.add_argument("--add-to-golden", action="store_true",
                        help="qemu (M55): a new golden.qcow2 from the installed one plus --install's packages (one NAT "
                             "boot for apt) and the current agent; the base packages are not downloaded again")
    parser.add_argument("--ca", type=Path, default=None, help="--net-image: the proxy CA's certificate (PEM)")
    parser.add_argument("--images", type=Path, default=Path("/srv/aether-vm/images"),
                        help="--net-image: where the installed golden.qcow2 and golden.json are")
    args = parser.parse_args(argv)

    global boot_disk
    boot_disk = BOOT_DISKS[args.backend]()
    if args.grub_only:
        write_grub(args.grub_only)
        say(f"boot entry written to {args.grub_only}")
        return 0
    if args.net_image:
        if args.backend != "qemu":
            say("--net-image is for the G16: add --backend qemu")
            return 1
        return main_net_image(args)
    if args.add_to_golden:
        if args.backend != "qemu":
            say("--add-to-golden is for the G16: add --backend qemu")
            return 1
        return main_add_to_golden(args)
    if args.backend == "qemu":
        return main_qemu(args)

    directory = vm_dir()
    directory.mkdir(parents=True, exist_ok=True)
    vm = VirtualMachine(directory)
    if args.update_agent:
        return update_agent(vm)
    if args.repair:
        return repair(vm)
    if args.install:
        return install(vm, args.install, args.max_mb)
    (directory / "provisioned").unlink(missing_ok=True)
    if args.resume and vm.disk.exists():
        say("resuming on the existing disk")
    else:
        prepare(vm, args.image or Path.home() / "models" / "vm" / "disk.raw")
        if not boot_once(vm):
            return 1
    return finish(vm, directory, args.max_mb)


def download_dir(entry: dict) -> Path:
    """~/aether-vm-download/<serial>: where step 6 put the pinned build on the G16."""
    serial = re.search(r"(\d{8}-\d+)", entry["file"])
    return Path.home() / "aether-vm-download" / (serial.group(1) if serial else "")


def extract_image(image: Path, entry: dict) -> None:
    """Take the raw disk out of the pinned archive next to it, once; the archive is verified first, so
    nothing unverified is ever unpacked (check_image then checks the result against the archive)."""
    if image.exists():
        return
    if image.name != entry["raw"]:
        raise VMError("BAD_IMAGE", f"{image} is missing and is not the archive's {entry['raw']}")
    archive = image.parent / entry["file"]
    verify_image(archive, entry["sha512"])
    say(f"extracting {entry['raw']} from {archive.name} (sparse)")
    run_tool(["tar", "--sparse", "-xJf", str(archive), "-C", str(image.parent), entry["raw"]])


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def make_golden(vm: VirtualMachine, directory: Path, entry: dict, games: Path | None) -> Path:
    """Convert the provisioned raw disk into golden.qcow2 (the backing file of every aether-vmctl boot)
    and write golden.json: what it was built from and with, so a later image can be compared with it."""
    golden = directory / "golden.qcow2"
    golden.unlink(missing_ok=True)
    say("converting the disk to golden.qcow2")
    run_tool(["qemu-img", "convert", "-q", "-f", "raw", "-O", "qcow2", str(vm.disk), str(golden)])
    packages = directory / "packages.txt"
    manifest = {
        "made": time.strftime("%Y-%m-%d %H:%M:%S"),
        "image": {"file": entry["file"], "sha512": entry["sha512"]},
        "golden_sha256": file_sha256(golden),
        "agent_sha256": hashlib.sha256(AGENT.read_bytes()).hexdigest(),
        "units_sha256": {name: hashlib.sha256(text.encode()).hexdigest() for name, text in UNITS.items()},
        "games": {p.name: file_sha256(p) for p in stories(games)} if games else {},
        "packages": packages.read_text().splitlines() if packages.exists() else [],
        "qemu": run_tool(["qemu-system-x86_64", "--version"]).splitlines()[0],
        "ovmf": run_tool(["dpkg-query", "-W", "-f=${Version}", "ovmf"]).strip(),
    }
    (directory / "golden.json").write_text(json.dumps(manifest, indent=1) + "\n")
    return golden


def dry_run(vm: VirtualMachine) -> int:
    """Boot without a network and log in on the console: KVM, OVMF, grub on the removable EFI path, hvc0
    and the file copy all work, before anything is downloaded. Root is locked again either way."""
    say("dry run: boot without a network and log in on the console")
    write_grub(vm.disk)
    vm.start(network=False)
    try:
        firstboot_and_login(vm)
        out = check(vm, "uname -r; tty; findmnt -no SOURCE /; ip -br link | grep -vc '^lo ' || true", 60)
        for line in out.strip().splitlines()[-4:]:
            say(f"  {line.strip()}")
        put_bytes(vm, "/tmp/aether-check", os.urandom(6000))
        say("  a 6000-byte file copied over the console and checked")
        check(vm, "passwd -l root >/dev/null")
        vm.send("poweroff\n")
        vm.process.wait(120)
    except (VMError, subprocess.TimeoutExpired) as exc:
        say(f"failed: {exc}")
        try:
            check(vm, "passwd -l root >/dev/null", 60)
        except VMError:
            pass
        return 1
    finally:
        vm.stop()
    say("dry run passed: nothing was downloaded; the disk is thrown away by the next run")
    return 0


def main_qemu(args) -> int:
    """The G16: prepare, boot 1 (clear root), then either the dry run or boot 2 (the one networked boot)
    and golden.qcow2 with its manifest. Run as ych in the build folder, never as root."""
    if os.geteuid() == 0:
        say("run this as ych, not root: only the last step (installing golden.qcow2) takes sudo")
        return 1
    entry = IMAGES["x86_64"]
    directory = Path(args.dir or Path.home() / "aether-vm-build")
    directory.mkdir(parents=True, exist_ok=True)
    image = Path(args.image or download_dir(entry) / entry["raw"])
    games = Path(args.games or directory / "games")
    for stale in ("provisioned", "golden.qcow2", "golden.json", "packages.txt"):
        (directory / stale).unlink(missing_ok=True)
    vm = QemuVM(directory)
    try:
        extract_image(image, entry)
        prepare(vm, image, "x86_64")
    except VMError as exc:
        say(f"failed: {exc}")
        return 1
    if not boot_once(vm):
        return 1
    if args.dry_run:
        return dry_run(vm)
    if not games.is_dir() or not stories(games):
        say(f"no story files in {games}: copy data/games there first")
        return 1
    code = finish(vm, directory, args.max_mb, packages=PACKAGES + GAME_PACKAGES, games=games, agent_on_vsock=False)
    if code:
        return code
    golden = make_golden(vm, directory, entry, games)
    say(f"golden image: {golden} ({golden.stat().st_size >> 20} MB on disk), manifest {directory / 'golden.json'}")
    say("install it (the one sudo step): sudo install -o root -g root -m 0644 "
        f"{golden} {directory / 'golden.json'} /srv/aether-vm/images/")
    return 0


# ----------------------------------------------------------------------
# M42 (docs/m42.md §4): golden-net.qcow2, the online VM's image. A copy of the installed golden image (checked
# against golden.json first) with the proxy's CA in the system store, the forwarder 127.0.0.1:3128 -> vsock
# (2, 3128), the proxy variables for login shells, and the current agent (py.run's proxy and profile). Two
# boots without a network, like --update-agent: nothing is downloaded, and the workshop's golden.qcow2 stays
# byte-identical. The CA's key never comes near it: only the certificate is read.
# ----------------------------------------------------------------------

NET_CA_PATH = "/usr/local/share/ca-certificates/aether-net.crt"
PROXY_URL = "http://127.0.0.1:3128"
CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
NET_UNITS = {
    "aether-netfwd.service": """[Unit]
Description=Aether: 127.0.0.1:3128 to the G16's filtering proxy (vsock 2:3128), the only way out
After=network.target
[Service]
DynamicUser=yes
ExecStart=/usr/bin/socat TCP-LISTEN:3128,bind=127.0.0.1,reuseaddr,fork,max-children=16 VSOCK-CONNECT:2:3128
Restart=always
RestartSec=2
NoNewPrivileges=yes
[Install]
WantedBy=multi-user.target
""",
}
PROXY_VARS = (("http_proxy", PROXY_URL), ("https_proxy", PROXY_URL), ("HTTP_PROXY", PROXY_URL),
              ("HTTPS_PROXY", PROXY_URL), ("no_proxy", "localhost,127.0.0.1"), ("NO_PROXY", "localhost,127.0.0.1"),
              ("SSL_CERT_FILE", CA_BUNDLE), ("REQUESTS_CA_BUNDLE", CA_BUNDLE), ("CURL_CA_BUNDLE", CA_BUNDLE),
              ("PIP_CERT", CA_BUNDLE))
# M42 (12-14, feasibility review): no apt or git proxy files. Root is locked and py.run runs as aether, so apt
# never runs, and the image has no git (git over https would also need POST, which the proxy refuses by default).
NET_FILES = {
    "/etc/environment": "".join(f'{k}="{v}"\n' for k, v in PROXY_VARS),
    "/etc/profile.d/aether-proxy.sh": "".join(f"export {k}={v}\n" for k, v in PROXY_VARS),
}
# 12-20 (M54, the user's yes: YouTube in her VM's browser): Firefox ESR, locked to the proxy and its CA, with no
# telemetry, updates, accounts, saved passwords, add-ons or DNS over HTTPS, and the ad and tracking hosts blocked
# in the browser itself (they never reach the proxy). Written only when firefox-esr is among the --install packages.
BROWSER_PACKAGES = ("firefox-esr", "fonts-wqy-microhei")
FIREFOX_POLICIES_PATH = "/usr/lib/firefox-esr/distribution/policies.json"
FIREFOX_POLICIES = json.dumps({"policies": {
    "Proxy": {"Mode": "manual", "HTTPProxy": "127.0.0.1:3128", "UseHTTPProxyForAllProtocols": True,
              "Passthrough": "", "Locked": True},
    "Certificates": {"Install": [NET_CA_PATH]},
    "DNSOverHTTPS": {"Enabled": False, "Locked": True},
    "DisableTelemetry": True, "DisableFirefoxStudies": True, "DisablePocket": True, "DisableAppUpdate": True,
    "DisableFirefoxAccounts": True, "DisableDeveloperTools": True, "DisableFormHistory": True,
    "DontCheckDefaultBrowser": True, "NoDefaultBookmarks": True, "PasswordManagerEnabled": False,
    "OfferToSaveLogins": False, "NetworkPrediction": False, "CaptivePortal": False,
    "OverrideFirstRunPage": "", "OverridePostUpdatePage": "",
    "Homepage": {"URL": "https://www.youtube.com/", "StartPage": "homepage", "Locked": True},
    "ExtensionSettings": {"*": {"installation_mode": "blocked"}},
    "Permissions": {"Autoplay": {"Default": "allow-audio-video"}},
    "WebsiteFilter": {"Block": [f"*://*.{host}/*" for host in (
        "doubleclick.net", "googlesyndication.com", "googleadservices.com", "google-analytics.com",
        "googletagmanager.com", "googletagservices.com")]},
    "Preferences": {"network.http.http3.enable": {"Value": False, "Status": "locked"},
                    "media.autoplay.default": {"Value": 0, "Status": "locked"},
                    "browser.shell.checkDefaultBrowser": {"Value": False, "Status": "locked"}},
}}, indent=1) + "\n"
# 12-21 (M54 trials 7-8): YouTube's player keeps time by the audio clock. With no sound card Firefox has no audio
# output and the player errors; with ALSA's "null" device the samples vanish at once, the clock races (60 s of
# media in about a second), every frame is dropped and the player errors. snd-dummy, already in Debian's kernel,
# is a silent card driven by the kernel's real-time timer: nothing to download, no QEMU device, no host sound.
SOUND_MODULES_PATH = "/etc/modules-load.d/aether-sound.conf"
SOUND_MODULES = "snd-dummy\n"


def browser_files(packages) -> dict[str, str]:
    """The files the browser needs in golden-net (only when firefox-esr is installed)."""
    return {FIREFOX_POLICIES_PATH: FIREFOX_POLICIES, SOUND_MODULES_PATH: SOUND_MODULES} \
        if "firefox-esr" in packages else {}


PEM_CERT = re.compile(rb"\A-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\r?\n?\Z")


def read_ca(path: Path) -> bytes:
    """The CA certificate, exactly one PEM certificate and nothing else (never a key)."""
    data = Path(path).read_bytes()
    if len(data) > 16384 or not PEM_CERT.fullmatch(data) or b"PRIVATE" in data:
        raise VMError("BAD_CA", f"{path} is not one PEM certificate")
    return data


def net_image(vm: VirtualMachine, ca: bytes) -> int:
    """Boot 2 of --net-image (after boot_once): copy the CA, the forwarder, the proxy files and the agent in,
    each checked by SHA256 in the guest, then lock root and power off. Root is locked again on any failure."""
    write_grub(vm.disk)
    vm.start(network=False)
    try:
        firstboot_and_login(vm)
        say("logged in on the console (no network)")
        check(vm, "test -z \"$(ip -br link | grep -v '^lo ')\"", 60)  # still no interface but lo
        put_bytes(vm, NET_CA_PATH, ca)
        check(vm, "update-ca-certificates >/dev/null 2>&1 && test -L /etc/ssl/certs/aether-net.pem")
        for path, text in NET_FILES.items():
            put_file(vm, path, text)
        check(vm, "chmod 0644 /etc/environment /etc/profile.d/aether-proxy.sh")
        for name, unit in NET_UNITS.items():
            put_file(vm, f"/etc/systemd/system/{name}", unit)
        check(vm, "socat -h | grep -qi vsock-connect")  # socat 1.8 (the golden image has it)
        put_file(vm, "/opt/aether/agent.py", AGENT.read_text())
        for name, unit in UNITS.items():
            put_file(vm, f"/etc/systemd/system/{name}", unit)
        check(vm, "python3 -c \"import ast; ast.parse(open('/opt/aether/agent.py').read())\"")
        check(vm, "systemctl daemon-reload && systemctl enable -q " + " ".join(NET_UNITS) + " && "
                  "systemctl is-enabled -q " + " ".join([*NET_UNITS, *UNITS]))
        check(vm, "apt-get clean; passwd -l root >/dev/null")
        say("root locked again; powering off")
        vm.send("poweroff\n")
        vm.process.wait(120)
    except (VMError, subprocess.TimeoutExpired) as exc:
        say(f"failed: {exc}")
        try:  # never leave root without a password
            check(vm, "passwd -l root >/dev/null", 60)
            say("root locked again")
        except VMError:
            say("could not lock root: the disk is not used (no golden-net was made)")
        return 1
    finally:
        vm.stop()
    return 0


def main_net_image(args) -> int:
    """The G16, as ych: check the installed golden against golden.json, convert it to a raw disk in the build
    folder, two boots without a network, then golden-net.qcow2 and golden-net.json, and the one sudo step."""
    if os.geteuid() == 0:
        say("run this as ych, not root: only the last step (installing golden-net.qcow2) takes sudo")
        return 1
    if args.ca is None:
        say("--net-image needs --ca (the proxy's /var/lib/aether-net/ca/ca.crt, made by the user's step A1)")
        return 1
    directory = Path(args.dir or Path.home() / "aether-vm-build-net")
    images = Path(args.images)
    try:
        ca = read_ca(args.ca)
        manifest = json.loads((images / "golden.json").read_text())
        golden = images / "golden.qcow2"
        expected = manifest.get("golden_sha256")
        say(f"checking {golden} against golden.json")
        if not expected or file_sha256(golden) != expected:
            raise VMError("BAD_IMAGE", f"{golden} does not match golden.json's golden_sha256")
    except (OSError, ValueError, VMError) as exc:
        say(f"failed: {exc}")
        return 1
    directory.mkdir(parents=True, exist_ok=True)
    for stale in ("golden-net.qcow2", "golden-net.json", "disk.raw", "efi.vars"):
        (directory / stale).unlink(missing_ok=True)
    vm = QemuVM(directory)
    say(f"converting {golden.name} to a raw disk in {directory}")
    try:
        run_tool(["qemu-img", "convert", "-q", "-f", "qcow2", "-O", "raw", str(golden), str(vm.disk)])
    except VMError as exc:
        say(f"failed: {exc}")
        return 1
    if not boot_once(vm):
        return 1
    packages = list(getattr(args, "install", None) or [])
    if packages:  # 12-20 (M54): one boot with a NAT network for the packages the user agreed to, then as before
        if net_install(vm, packages, args.max_mb):
            return 1
        if not boot_once(vm):
            return 1
    if net_image(vm, ca):
        return 1
    made = directory / "golden-net.qcow2"
    say("converting the disk to golden-net.qcow2")
    try:
        run_tool(["qemu-img", "convert", "-q", "-f", "raw", "-O", "qcow2", str(vm.disk), str(made)])
    except VMError as exc:
        say(f"failed: {exc}")
        return 1
    net_manifest = {
        **manifest,
        "made": time.strftime("%Y-%m-%d %H:%M:%S"),
        "golden_sha256": file_sha256(made),
        "from_golden_sha256": expected,
        "agent_sha256": hashlib.sha256(AGENT.read_bytes()).hexdigest(),
        "ca_sha256": hashlib.sha256(ca).hexdigest(),
        "units_sha256": {**manifest.get("units_sha256", {}),
                         **{name: hashlib.sha256(text.encode()).hexdigest() for name, text in UNITS.items()},
                         **{name: hashlib.sha256(text.encode()).hexdigest() for name, text in NET_UNITS.items()}},
        "files_sha256": {path: hashlib.sha256(text.encode()).hexdigest() for path, text in {
            **NET_FILES, **browser_files(packages)}.items()},
        "net_packages": packages,
    }
    (directory / "golden-net.json").write_text(json.dumps(net_manifest, indent=1) + "\n")
    vm.disk.unlink(missing_ok=True)  # 6 GB the G16 does not need to keep
    say(f"golden-net image: {made} ({made.stat().st_size >> 20} MB on disk), manifest {directory / 'golden-net.json'}")
    say("install it (the one sudo step): sudo install -o root -g root -m 0644 "
        f"{made} {directory / 'golden-net.json'} {images}/")
    return 0


# ----------------------------------------------------------------------
# M55 (docs/m55.md): packages added to the installed golden image, like --net-image's install boot but the
# result is the workshop's own golden.qcow2. Only the added packages are downloaded; the agent and units are
# copied in again (the current ones), and root is locked before the disk is converted.
# ----------------------------------------------------------------------

def installed_golden(images: Path) -> tuple[Path, dict]:
    """The installed golden.qcow2 and its manifest, after checking the image against golden_sha256."""
    manifest = json.loads((images / "golden.json").read_text())
    golden = images / "golden.qcow2"
    expected = manifest.get("golden_sha256")
    say(f"checking {golden} against golden.json")
    if not expected or file_sha256(golden) != expected:
        raise VMError("BAD_IMAGE", f"{golden} does not match golden.json's golden_sha256")
    return golden, manifest


def refresh_agent(vm: VirtualMachine) -> int:
    """A boot without a network: the current agent and units in, checked, root locked, power off."""
    write_grub(vm.disk)
    vm.start(network=False)
    try:
        firstboot_and_login(vm)
        say("logged in on the console (no network)")
        check(vm, "test -z \"$(ip -br link | grep -v '^lo ')\"", 60)
        put_file(vm, "/opt/aether/agent.py", AGENT.read_text())
        for name, unit in UNITS.items():
            put_file(vm, f"/etc/systemd/system/{name}", unit)
        check(vm, "python3 -c \"import ast; ast.parse(open('/opt/aether/agent.py').read())\"")
        check(vm, "systemctl daemon-reload && systemctl is-enabled -q " + " ".join(UNITS))
        check(vm, "apt-get clean; passwd -l root >/dev/null")
        say("root locked again; powering off")
        vm.send("poweroff\n")
        vm.process.wait(120)
    except (VMError, subprocess.TimeoutExpired) as exc:
        say(f"failed: {exc}")
        try:
            check(vm, "passwd -l root >/dev/null", 60)
            say("root locked again")
        except VMError:
            say("could not lock root: the disk is not used (no golden was made)")
        return 1
    finally:
        vm.stop()
    return 0


def main_add_to_golden(args) -> int:
    """The G16, as ych: the installed golden, the packages the user agreed to (stopping over --max-mb), the
    current agent, then golden.qcow2 and golden.json in the build folder and the one sudo step."""
    if os.geteuid() == 0:
        say("run this as ych, not root: only the last step (installing golden.qcow2) takes sudo")
        return 1
    packages = list(args.install or [])
    directory = Path(args.dir or Path.home() / "aether-vm-build-games")
    images = Path(args.images)
    try:
        golden, manifest = installed_golden(images)
    except (OSError, ValueError, VMError) as exc:
        say(f"failed: {exc}")
        return 1
    directory.mkdir(parents=True, exist_ok=True)
    for stale in ("golden.qcow2", "golden.json", "disk.raw", "efi.vars"):
        (directory / stale).unlink(missing_ok=True)
    vm = QemuVM(directory)
    say(f"converting {golden.name} to a raw disk in {directory}")
    try:
        run_tool(["qemu-img", "convert", "-q", "-f", "qcow2", "-O", "raw", str(golden), str(vm.disk)])
    except VMError as exc:
        say(f"failed: {exc}")
        return 1
    if not boot_once(vm):
        return 1
    if packages:
        if net_install(vm, packages, args.max_mb):
            return 1
        if not boot_once(vm):
            return 1
    if refresh_agent(vm):
        return 1
    made = directory / "golden.qcow2"
    say("converting the disk to golden.qcow2")
    try:
        run_tool(["qemu-img", "convert", "-q", "-f", "raw", "-O", "qcow2", str(vm.disk), str(made)])
    except VMError as exc:
        say(f"failed: {exc}")
        return 1
    added = [p for p in packages if p not in manifest.get("added_packages", [])]
    new = {
        **manifest,
        "made": time.strftime("%Y-%m-%d %H:%M:%S"),
        "golden_sha256": file_sha256(made),
        "from_golden_sha256": manifest["golden_sha256"],
        "agent_sha256": hashlib.sha256(AGENT.read_bytes()).hexdigest(),
        "units_sha256": {**manifest.get("units_sha256", {}),
                         **{name: hashlib.sha256(text.encode()).hexdigest() for name, text in UNITS.items()}},
        "added_packages": [*manifest.get("added_packages", []), *added],
    }
    (directory / "golden.json").write_text(json.dumps(new, indent=1) + "\n")
    vm.disk.unlink(missing_ok=True)
    say(f"golden image: {made} ({made.stat().st_size >> 20} MB on disk), manifest {directory / 'golden.json'}")
    say("install it (the one sudo step): sudo install -o root -g root -m 0644 "
        f"{made} {directory / 'golden.json'} /srv/aether-vm/images/")  # where the host serves it; --images is only the source
    return 0


def download_size_mb(plan: str) -> float:
    """apt's "Need to get 71.2 MB of archives" in MB (0 when apt names no size)."""
    need = re.search(r"Need to get ([\d.,]+) ([kMG]?B)", plan)
    if not need:
        return 0.0
    value, unit = float(need.group(1).replace(",", "")), need.group(2)
    return value / 1024 if unit == "kB" else value * 1024 if unit == "GB" else value / 2**20 if unit == "B" else value


def net_install(vm: VirtualMachine, packages: list[str], max_mb: float) -> int:
    """12-20 (M54): for --net-image --install: one maintenance boot with QEMU's NAT network, apt installs the
    packages (stopping first when the download is over --max-mb), Firefox gets its locked policies, power off.
    Root stays password-less only until the next boot (net_image) locks it; on any failure it is locked here."""
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9.+-]+", p) for p in packages):
        say("invalid package name")
        return 1
    write_grub(vm.disk)
    vm.start(network=True)
    try:
        firstboot_and_login(vm)
        check(vm, "apt-get update -qq", 600)
        plan = check(vm, f"apt-get install --no-install-recommends --assume-no {' '.join(packages)} 2>&1 || true")
        size_mb = download_size_mb(plan)
        say(f"packages to download: {size_mb:.1f} MB (limit {max_mb:.0f} MB)")
        if size_mb > max_mb:
            say("over the agreed limit: stopping without installing")
            check(vm, "passwd -l root >/dev/null")
            return 2
        check(vm, f"apt-get install -y -qq --no-install-recommends {' '.join(packages)} >/tmp/apt.log 2>&1 "
                  "|| (tail -20 /tmp/apt.log; false)", 1800)
        if "firefox-esr" in packages:
            check(vm, f"mkdir -p {os.path.dirname(FIREFOX_POLICIES_PATH)}")
            put_file(vm, FIREFOX_POLICIES_PATH, FIREFOX_POLICIES)
            check(vm, f"chmod 0644 {FIREFOX_POLICIES_PATH} && firefox-esr --version")
            put_file(vm, SOUND_MODULES_PATH, SOUND_MODULES)
            check(vm, f"chmod 0644 {SOUND_MODULES_PATH} && usermod -aG audio aether && modprobe snd-dummy "
                      "&& test -e /dev/snd/pcmC0D0p")
        check(vm, "apt-get clean")
        say("installed; powering off (the next boot locks root)")
        vm.send("poweroff\n")
        vm.process.wait(120)
    except (VMError, subprocess.TimeoutExpired) as exc:
        say(f"failed: {exc}")
        try:
            check(vm, "passwd -l root >/dev/null", 60)
            say("root locked again")
        except VMError:
            say("could not lock root: the disk is not used (no golden-net was made)")
        return 1
    finally:
        vm.stop()
    return 0


def prepare(vm: VirtualMachine, image: Path, arch: str = "arm64") -> None:
    check_image(image, arch)
    vm.efi.unlink(missing_ok=True)
    say(f"cloning {image} -> {vm.disk} and growing it to {DISK_GB} GB")
    clone(image, vm.disk)
    with open(vm.disk, "r+b") as fh:
        fh.truncate(DISK_GB * 2**30)


def boot_once(vm: VirtualMachine) -> bool:
    say("boot 1: clear root's password (no password is ever set), then power off")
    write_grub(vm.disk, 'systemd.run="passwd -d root" systemd.run_success_action=poweroff')
    vm.start(network=False)
    try:
        vm.process.wait(300)
    except subprocess.TimeoutExpired:
        tail = "\n".join(list(vm.console)[-10:])
        vm.stop()
        say(f"boot 1 did not finish:\n{tail}")
        return False
    vm.stop()
    return True


def install(vm: VirtualMachine, packages: list[str], max_mb: float) -> int:
    """Maintenance boot with a NAT network: install packages the user agreed to (checking the download
    size first), copy the current agent, lock root again. The network exists only during this boot."""
    if not vm.provisioned():
        say("the VM is not provisioned")
        return 1
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9.+-]+", p) for p in packages):
        say("invalid package name")
        return 1
    if not boot_once(vm):
        return 1
    write_grub(vm.disk)
    vm.start(network=True)
    try:
        firstboot_and_login(vm)
        check(vm, "apt-get update -qq", 600)
        plan = check(vm, f"apt-get install --no-install-recommends --assume-no {' '.join(packages)} 2>&1 || true")
        need = re.search(r"Need to get ([\d.,]+) ([kMG]?B)", plan)
        size_mb = 0.0
        if need:
            value = float(need.group(1).replace(",", ""))
            unit = need.group(2)
            size_mb = value / 1024 if unit == "kB" else value * 1024 if unit == "GB" else value / 2**20 if unit == "B" \
                else value
        say(f"packages to download: {size_mb:.1f} MB (limit {max_mb:.0f} MB)")
        if size_mb > max_mb:
            say("over the agreed limit: stopping without installing")
            check(vm, "passwd -l root >/dev/null")
            return 2
        check(vm, f"apt-get install -y -qq --no-install-recommends {' '.join(packages)} >/tmp/apt.log 2>&1 "
                  "|| (tail -20 /tmp/apt.log; false)", 1800)
        check(vm, "apt-get clean")
        put_file(vm, "/opt/aether/agent.py", AGENT.read_text())
        check(vm, "mkdir -p /srv/world/games && chown aether:aether /srv/world/games")
        check(vm, "systemctl restart aether-agent && sleep 2 && systemctl is-active aether-agent")
        check(vm, "passwd -l root >/dev/null")
        say("installed; agent updated; root locked again; powering off")
        vm.send("poweroff\n")
        vm.process.wait(120)
    except VMError as exc:
        say(f"failed: {exc}")
        try:  # never leave root without a password
            check(vm, "passwd -l root >/dev/null", 60)
            say("root locked again")
        except VMError:
            say("could not lock root: run --install again or --update-agent")
        return 1
    finally:
        vm.stop()
    return 0


def repair(vm: VirtualMachine) -> int:
    """Maintenance boot: systemd-fsck checks the root filesystem before it is mounted writable,
    repairs what it finds, and the VM powers off. A VM stopped mid-write (a crash, a kill) can leave
    ext4 metadata with bad checksums; the kernel then remounts it read-only and programs crash."""
    if not vm.provisioned():
        say("the VM is not provisioned")
        return 1
    say("repair boot: forced fsck of the root filesystem, then power off")
    write_grub(vm.disk, 'fsck.mode=force fsck.repair=yes systemd.run="sync" systemd.run_success_action=poweroff')
    vm.start(network=False)
    try:
        vm.process.wait(600)
    except subprocess.TimeoutExpired:
        vm.stop()
        say("the repair boot did not finish")
        return 1
    finally:
        vm.stop()
        write_grub(vm.disk)
    text = vm._console_text
    lines = [l.strip() for l in text.splitlines() if "fsck" in l.lower() or "vda1" in l or "FIXED" in l.upper()]
    for line in lines[-12:]:
        say(f"  {line[:160]}")
    if "EXT4-fs error" in text:
        say("the kernel still reported filesystem errors")
        return 2
    say("filesystem checked; boot entry restored")
    return 0


def update_agent(vm: VirtualMachine) -> int:
    """Maintenance boot: unlock root for one boot, copy the agent and units, lock root again."""
    if not vm.provisioned():
        say("the VM is not provisioned")
        return 1
    if not boot_once(vm):
        return 1
    write_grub(vm.disk)
    vm.start(network=False)
    try:
        firstboot_and_login(vm)
        put_file(vm, "/opt/aether/agent.py", AGENT.read_text())
        for name, unit in UNITS.items():
            put_file(vm, f"/etc/systemd/system/{name}", unit)
        check(vm, "systemctl daemon-reload && systemctl restart aether-agent && sleep 2 && "
                  "systemctl is-active aether-agent")
        check(vm, "passwd -l root >/dev/null")
        say("agent updated; root locked again; powering off")
        vm.send("poweroff\n")
        vm.process.wait(120)
    except VMError as exc:
        say(f"failed: {exc}")
        return 1
    finally:
        vm.stop()
    return 0


def finish(vm: VirtualMachine, directory: Path, max_mb: float, packages: tuple[str, ...] = PACKAGES,
           games: Path | None = None, agent_on_vsock: bool = True) -> int:
    """Boot 2. 12-13 (the G16): ``packages`` adds the games' interpreters, ``games`` the story files, and
    without a vsock device (``agent_on_vsock=False``) the agent is only checked to be installed, enabled and
    valid Python; the installed package list is kept in ``packages.txt`` for the image's manifest."""
    say("boot 2: provision with a NAT network")
    write_grub(vm.disk)
    vm.start(network=True)
    try:
        firstboot_and_login(vm)
        say("logged in on the console")
        check(vm, "growpart /dev/vda 1 >/dev/null 2>&1 || true; resize2fs /dev/vda1 >/dev/null 2>&1 || true")
        check(vm, "apt-get update -qq", 600)
        plan = check(vm, f"apt-get install --no-install-recommends --assume-no {' '.join(packages)} 2>&1 || true")
        need = re.search(r"Need to get ([\d.,]+) ([kMG]B)", plan)
        size_mb = 0.0
        if need:
            value = float(need.group(1).replace(",", ""))
            size_mb = value / 1024 if need.group(2) == "kB" else value * 1024 if need.group(2) == "GB" else value
        say(f"packages to download: {size_mb:.0f} MB (limit {max_mb:.0f} MB)")
        if size_mb > max_mb:
            say("over the agreed limit: stopping without installing")
            return 2
        check(vm, f"apt-get install -y -qq --no-install-recommends {' '.join(packages)} >/tmp/apt.log 2>&1 "
                  "|| (tail -20 /tmp/apt.log; false)", 1800)
        # growpart comes with cloud-guest-utils, which the image may only have now
        check(vm, "growpart /dev/vda 1 >/dev/null 2>&1 || true; resize2fs /dev/vda1 >/dev/null 2>&1 || true")
        say("installed; adding the world")
        check(vm, "id aether >/dev/null 2>&1 || useradd -m -s /bin/bash aether")
        check(vm, "mkdir -p /srv/world /opt/aether && chown aether:aether /srv/world")
        agent = AGENT.read_text()
        put_file(vm, "/opt/aether/agent.py", agent)
        for name, unit in UNITS.items():
            put_file(vm, f"/etc/systemd/system/{name}", unit)
        if games is not None:
            check(vm, "mkdir -p /srv/world/games")
            for skipped in sorted(set(games.iterdir()) - set(stories(games))):
                say(f"  skipped (not a story file name): {skipped.name}")
            for story in stories(games):
                put_bytes(vm, f"/srv/world/games/{story.name}", story.read_bytes())
                say(f"  game {story.name}")
            check(vm, "chown -R aether:aether /srv/world/games")
        check(vm, "systemctl daemon-reload && systemctl enable -q " + " ".join(UNITS))
        check(vm, "systemctl disable -q --now unattended-upgrades apt-daily.timer apt-daily-upgrade.timer "
                  "2>/dev/null || true")
        if agent_on_vsock:
            check(vm, "systemctl start " + " ".join(UNITS) + " && sleep 4 && systemctl is-active " + " ".join(UNITS))
        else:
            screen = [name for name in UNITS if name != "aether-agent.service"]
            check(vm, "systemctl start " + " ".join(screen) + " && sleep 4 && systemctl is-active " + " ".join(screen))
            check(vm, "systemctl is-enabled -q aether-agent.service && "
                      "python3 -c \"import ast; ast.parse(open('/opt/aether/agent.py').read())\"")
        # 12-13 (review): each line tagged, so a prompt or kernel message glued to one cannot hide a package
        listing = check(vm, "dpkg-query -W -f='PKG ${Package} ${Version}\\n'")
        kept = [m.group(1) for m in (re.search(r"PKG (\S+ \S+)\s*$", line) for line in listing.splitlines())
                if m and PACKAGE_LINE.fullmatch(m.group(1))]
        (directory / "packages.txt").write_text("".join(name + "\n" for name in kept))
        check(vm, "apt-get clean && passwd -l root >/dev/null")
        say("root locked again; powering off")
        vm.send("poweroff\n")
        vm.process.wait(120)
    except VMError as exc:
        say(f"failed: {exc}")
        return 1
    finally:
        vm.stop()
    (directory / "provisioned").write_text(time.strftime("%Y-%m-%d %H:%M:%S\n"))
    say(f"done: {vm.disk}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
