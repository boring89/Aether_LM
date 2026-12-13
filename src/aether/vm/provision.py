"""Build Aether's VM world from the Debian 13 nocloud image (M8 VM).

    PYTHONPATH=src .venv/bin/python -m aether.vm.provision [--image ~/models/vm/disk.raw] [--max-mb 500]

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
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .images import IMAGES, verify_extracted, verify_image
from .machine import VirtualMachine, VMError, clone, vm_dir

PACKAGES = ("xvfb", "openbox", "xterm", "mousepad", "xdotool", "imagemagick", "python3", "dbus-x11",
            "fonts-dejavu-core", "cloud-guest-utils")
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


def boot_entry(disk: Path) -> tuple[str, str, str]:
    """(kernel version, root PARTUUID, /boot filesystem UUID) from Debian's own grub.cfg on the disk."""
    data = disk.read_bytes()
    kernel = re.search(rb"linux\t/boot/vmlinuz-(\S+) root=PARTUUID=(\S+) ro", data)
    uuid = re.search(rb"search\.fs_uuid (\S+) root", data)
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


def put_file(vm: VirtualMachine, path: str, text: str) -> None:
    """Write a file in the guest through the console: base64 in short lines (a heredoc's terminator
    would share its line with run()'s status echo, and long lines can overflow the tty buffer)."""
    import base64
    data = base64.b64encode(text.encode()).decode()
    check(vm, "rm -f /tmp/aether.b64")
    for i in range(0, len(data), 512):
        check(vm, f"printf '%s' '{data[i:i + 512]}' >> /tmp/aether.b64")
    check(vm, f"base64 -d /tmp/aether.b64 > {path} && rm /tmp/aether.b64")


def check(vm: VirtualMachine, command: str, timeout: float = 600) -> str:
    status, out = vm.run(command, timeout)
    if status != 0:
        raise VMError("PROVISION_FAILED", f"`{command}` exited {status}:\n{out[-800:]}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--image", type=Path, default=Path.home() / "models" / "vm" / "disk.raw")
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
    args = parser.parse_args(argv)

    global boot_disk
    boot_disk = BOOT_DISKS[args.backend]()
    if args.grub_only:
        write_grub(args.grub_only)
        say(f"boot entry written to {args.grub_only}")
        return 0
    if args.backend != "mac":
        # 12-13: booting under QEMU for provisioning (one networked boot, outside vmctl, which
        # refuses any network) is step 7 of docs/vm-g16-plan.md and not built yet
        say("only --grub-only works with --backend qemu so far")
        return 1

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
        prepare(vm, args.image)
        if not boot_once(vm):
            return 1
    return finish(vm, directory, args.max_mb)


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


def finish(vm: VirtualMachine, directory: Path, max_mb: float) -> int:
    say("boot 2: provision with a NAT network")
    write_grub(vm.disk)
    vm.start(network=True)
    try:
        firstboot_and_login(vm)
        say("logged in on the console")
        check(vm, "growpart /dev/vda 1 >/dev/null 2>&1 || true; resize2fs /dev/vda1 >/dev/null 2>&1 || true")
        check(vm, "apt-get update -qq", 600)
        plan = check(vm, f"apt-get install --no-install-recommends --assume-no {' '.join(PACKAGES)} 2>&1 || true")
        need = re.search(r"Need to get ([\d.,]+) ([kMG]B)", plan)
        size_mb = 0.0
        if need:
            value = float(need.group(1).replace(",", ""))
            size_mb = value / 1024 if need.group(2) == "kB" else value * 1024 if need.group(2) == "GB" else value
        say(f"packages to download: {size_mb:.0f} MB (limit {max_mb:.0f} MB)")
        if size_mb > max_mb:
            say("over the agreed limit: stopping without installing")
            return 2
        check(vm, f"apt-get install -y -qq --no-install-recommends {' '.join(PACKAGES)} >/tmp/apt.log 2>&1 "
                  "|| (tail -20 /tmp/apt.log; false)", 1800)
        say("installed; adding the world")
        check(vm, "id aether >/dev/null 2>&1 || useradd -m -s /bin/bash aether")
        check(vm, "mkdir -p /srv/world /opt/aether && chown aether:aether /srv/world")
        agent = AGENT.read_text()
        put_file(vm, "/opt/aether/agent.py", agent)
        for name, unit in UNITS.items():
            put_file(vm, f"/etc/systemd/system/{name}", unit)
        check(vm, "systemctl daemon-reload && systemctl enable -q " + " ".join(UNITS))
        check(vm, "systemctl disable -q --now unattended-upgrades apt-daily.timer apt-daily-upgrade.timer "
                  "2>/dev/null || true")
        check(vm, "systemctl start " + " ".join(UNITS) + " && sleep 4 && systemctl is-active " + " ".join(UNITS))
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
