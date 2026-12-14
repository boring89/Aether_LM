"""The online VM's proxy on the G16, for the user (M42, docs/m42.md §5, §8).

    .venv/bin/python scripts/vm_net.py status            # on, off or cut; today's numbers; how to lift a cut;
                                                         # whether the proxy knows the household's own address
    .venv/bin/python scripts/vm_net.py log [--tail N]    # the proxy's lines of the online VM's last boot
    .venv/bin/python scripts/vm_net.py log --local       # the Mac's mirror, data/vm-net/log.jsonl
    .venv/bin/python scripts/vm_net.py off               # netflag/OFF: the proxy refuses at once
    .venv/bin/python scripts/vm_net.py on                # removes netflag/OFF (never the root flag or a cut)

It speaks to aether-vmctl through the same ssh key and forced command as the daemon (the key is used by ssh,
never read here). The host is AETHER_VM_HOST, else the daemon's plist's. ``on`` is the one verb the daemon itself
cannot send (it is not in remote.VERBS), so it builds its ssh command here. The root-owned /etc/aether-net/OFF
and a sticky cut are lifted only with sudo on the G16; ``status`` prints the command.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aether.config import settings  # noqa: E402
from aether.vm.machine import VMError  # noqa: E402
from aether.vm.online import from_net_status, own_address_line, own_address_paused, report_line  # noqa: E402
from aether.vm.remote import SSH_OPTIONS, SSHTransport, parse_reply  # noqa: E402

PLIST = Path.home() / "Library" / "LaunchAgents" / "com.aether.daemon.plist"
CUT_FILE = "/var/lib/aether-net/cut.json"
ROOT_FLAG = "/etc/aether-net/OFF"


def plist_env(name: str, plist: Path = PLIST) -> str:
    """One of the daemon's environment variables, from its launchd plist ("" when absent)."""
    try:
        done = subprocess.run(["plutil", "-extract", f"EnvironmentVariables.{name}", "raw", str(plist)],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def setting(name: str) -> str:
    return os.environ.get(name, "").strip() or plist_env(name)


def net_enabled() -> bool:
    return setting("AETHER_VM_NET").lower() in ("1", "true", "yes")


def transport() -> SSHTransport:
    host = setting("AETHER_VM_HOST")
    if not host or host == "local":
        raise VMError("INVALID_HOST", "AETHER_VM_HOST does not name the G16 (here or in the daemon's plist)")
    key = Path(setting("AETHER_VM_KEY") or settings.VM_KEY).expanduser()
    known = Path(setting("AETHER_VM_KNOWN_HOSTS") or settings.VM_KNOWN_HOSTS).expanduser()
    return SSHTransport(host, key, known)


def net_on(link: SSHTransport, timeout: float = 15.0) -> dict:
    """``net-on``: the same ssh options and forced command as every other verb (SSHTransport.argv refuses it)."""
    argv = [link.ssh, *SSH_OPTIONS, "-i", str(link.key), "-o", f"UserKnownHostsFile={link.known_hosts}",
            link.target, "net-on"]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise VMError("REMOTE_TIMEOUT", f"net-on: {link.target} did not answer in {timeout:.0f}s") from exc
    except OSError as exc:
        raise VMError("REMOTE_UNREACHABLE", f"net-on: {exc}") from exc
    return parse_reply("net-on", done.returncode, done.stdout, done.stderr)


def lift_hints(net: dict, host: str) -> list[str]:
    """What only the user can lift, and the exact command (sudo on the G16)."""
    hints = []
    status = net.get("status") if isinstance(net.get("status"), dict) else {}
    cut = status.get("cut") if isinstance(status.get("cut"), dict) else None
    flags = net.get("flags") if isinstance(net.get("flags"), dict) else {}
    full_log = bool(cut) and cut.get("reason") == "LOG_CAP"
    if full_log:   # 12-14 (review): removing cut.json does not reopen a full day
        hints.append("the day's request log is full: the network stays cut until local midnight (a restart "
                     "does not reopen it)")
    if cut and (cut.get("sticky") or (not full_log and not isinstance(cut.get("until"), (int, float)))):
        hints.append(f"a sticky cut ({cut.get('reason') or 'anomaly'}): lift it on the G16 with "
                     f"`ssh <you>@{host}` then `sudo rm {CUT_FILE}`")
    elif cut and not full_log:
        hints.append(f"a cut ({cut.get('reason') or 'anomaly'}) lifts by itself at "
                     f"{time.strftime('%m-%d %H:%M', time.localtime(cut['until']))}; or now: `sudo rm {CUT_FILE}`")
    if flags.get("root") not in (None, False):
        hints.append(f"the root flag is set: only `sudo rm {ROOT_FLAG}` on the G16 turns it on again")
    if flags.get("netflag") is True:
        hints.append("netflag/OFF is set: `vm_net.py on` removes it")
    elif flags.get("netflag") not in (None, False):
        hints.append(f"netflag: {flags.get('netflag')} (the proxy counts it as off)")
    if not net.get("golden"):
        hints.append("no golden-net image yet (docs/m42.md §8 B)")
    if status and net.get("proxy") != "absent":   # 12-14: the proxy learns the household's public address
        # itself; the address is never shown. Not for a stopped proxy: its status is what it last wrote.
        hints.append(own_address_line(status.get("own_address"),
                                      paused=own_address_paused(net.get("proxy"), status.get("off_by"))))
    return hints


def show_line(line: dict) -> str:
    when = time.strftime("%m-%d %H:%M:%S", time.localtime(line["t"])) if isinstance(line.get("t"), (int, float)) else "?"
    return (f"{when} {line.get('method', '?'):<7} {str(line.get('host') or '-')[:50]:<30} "
            f"{str(line.get('path') or '')[:60]:<40} {line.get('status', '-')} {line.get('bytes_in', 0)} B "
            f"{line.get('verdict', '')}")


def main(argv: list[str], out=print) -> int:
    verb = argv[0] if argv else "status"
    if verb not in ("status", "log", "off", "on"):
        out(__doc__)
        return 2
    if verb == "log" and "--local" in argv:
        path = settings.DATA_DIR / "vm-net" / "log.jsonl"
        tail = int(argv[argv.index("--tail") + 1]) if "--tail" in argv else 50
        try:
            lines = path.read_text(encoding="utf-8").splitlines()[-tail:]
        except OSError:
            out(f"no mirror yet ({path})")
            return 0
        for raw in lines:
            try:
                out(show_line(json.loads(raw)))
            except (ValueError, TypeError, AttributeError):
                continue
        return 0
    try:
        link = transport()
        if verb == "status":
            net = link.run("net-status")
            out(report_line(from_net_status(net), True) + ("" if net_enabled() else "  [AETHER_VM_NET is 0 in the daemon]"))
            for hint in lift_hints(net, link.target.split("@", 1)[1]):
                out(f"- {hint}")
        elif verb == "log":
            tail = int(argv[argv.index("--tail") + 1]) if "--tail" in argv else 50
            vm = argv[argv.index("--vm") + 1] if "--vm" in argv else "online"
            reply = link.run("net-log", vm, "--tail", str(max(1, min(500, tail))))
            out(f"CID {reply.get('cid')}: {len(reply.get('lines') or [])} lines")
            for line in reply.get("lines") or []:
                if isinstance(line, dict):
                    out(show_line(line))
        elif verb == "off":
            link.run("net-off")
            out("off: netflag/OFF is set; the proxy refuses new requests and closes open ones within a second")
        else:
            reply = net_on(link)
            out("netflag/OFF removed" + ("; still OFF: the root flag is set (sudo rm /etc/aether-net/OFF)"
                                         if reply.get("off") else ""))
    except VMError as exc:
        out(f"{verb}: {exc.code}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
