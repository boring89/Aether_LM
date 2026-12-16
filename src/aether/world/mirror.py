"""M52: her pictures, drawn from the world's state: what she sees in the mirror, and what she sees ahead of her.

One entry point, ``render(kind, state_reply, out)``: the world's ``state`` answer (the same a spectator gets, or a
``Replay.at`` result) in, a PNG out. The spectator draws it (``--mirror-shot`` / ``--eyes-shot``): her, standing
at rest and dressed as her look says, seen from her own eyes. No words are drawn on it.

Where it is drawn is a setting, ``AETHER_WORLD_RENDER_AT``:

- ``mac`` (today): Godot on this machine, with its GPU and a window, about two seconds.
- ``g16``: Godot on the G16's Intel Arc iGPU under a virtual X display, through ssh; the frame goes in on stdin and
  the PNG comes back on stdout (``scripts/g16/world-render.sh`` is the far end). ``VK_ICD_FILENAMES`` names only
  Intel's Vulkan driver, so the NVIDIA card that serves the 9B is never opened. Not set up yet: see docs/m52.md.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SPECTATOR = ROOT / "godot" / "spectator"
GODOT = Path(os.environ.get("AETHER_GODOT", str(Path.home() / "aether-world-godot/Godot.app/Contents/MacOS/Godot")))
KINDS = ("mirror", "eyes")  # hers: what reaches her eyes
MONITOR = "monitor"  # 12-16: the user's monitor, for the dashboard only; never painted for her
DRAWN = KINDS + (MONITOR,)
WORLD_JSON = ROOT / "godot" / "world" / "world.json"
PLACES = ("mac", "g16")
PNG = b"\x89PNG\r\n\x1a\n"
MAX_PNG = 8 * 1024 * 1024

# the G16 end (scripts/g16/world-render.sh, installed next to the world server)
G16_TARGET = os.environ.get("AETHER_WORLD_RENDER_SSH", "ych@192.168.0.249").strip()
G16_SCRIPT = "/srv/aether-world/world-render.sh"
G16_GODOT = "/srv/aether-world/godot/Godot_v4.8-stable_linux.x86_64"
G16_SPECTATOR = "/srv/aether-world/render/spectator"  # 12-16: a folder of its own; the running world keeps its world.json
G16_ICD = "/usr/share/vulkan/icd.d/intel_icd.json"


def where() -> str:
    at = os.environ.get("AETHER_WORLD_RENDER_AT", "mac").strip().lower()
    if at not in PLACES:
        raise ValueError(f"AETHER_WORLD_RENDER_AT is mac or g16, not {at!r}")
    return at


def frame(reply: dict) -> dict:
    """The one frame the spectator draws, from a ``state`` answer (or a ``Replay.at`` result)."""
    return {"state": reply["state"], "time": reply["time"], "weather": reply["weather"], "agent": reply.get("agent")}


def monitor_frame(reply: dict, definition: dict | None = None) -> dict:
    """The user's monitor (12-16): the same state, drawn as a one-frame film through the monitor's fixed camera.
    Her body stands where it is (no live ragdoll pose)."""
    definition = definition or json.loads(WORLD_JSON.read_text())
    return dict(frame(reply), camera=dict(definition["monitor"], id=None), pose=[])


def mac_argv(kind: str, frame_path: Path, out: Path, size: tuple[int, int], godot: Path | None = None) -> list[str]:
    if kind == MONITOR:  # a film of one frame; ``out`` is then a folder
        return [str(godot or GODOT), "--path", str(SPECTATOR), "--resolution", f"{size[0]}x{size[1]}", "--",
                "--film", str(frame_path), "--out", str(out)]
    return [str(godot or GODOT), "--path", str(SPECTATOR), "--resolution", f"{size[0]}x{size[1]}", "--",
            f"--{kind}-shot", str(frame_path), "--out", str(out)]


def g16_argv(kind: str, size: tuple[int, int], target: str = "", key: str = "", known_hosts: str = "") -> list[str]:
    """ssh to the G16 running the render script there: the frame on stdin, the PNG on stdout. The options follow
    the world's own ssh (bridge.ssh_argv): no config file, no forwarding, strict host keys, batch mode."""
    from .bridge import ssh_argv
    if kind not in DRAWN:
        raise ValueError(kind)
    argv = ssh_argv(target or G16_TARGET, G16_SCRIPT, key, known_hosts)
    argv[-1] = f"{G16_SCRIPT} {kind} {int(size[0])}x{int(size[1])}"  # fixed words and two numbers only
    return argv


def render(kind: str, reply: dict, out: Path, at: str | None = None, timeout: float = 90.0,
           size: tuple[int, int] = (768, 768), godot: Path | None = None) -> Path:
    """Draw her picture (``mirror`` or ``eyes``), or the user's ``monitor``, into ``out`` (PNG). Raises
    ``RuntimeError`` when none came."""
    if kind not in DRAWN:
        raise ValueError(kind)
    at = at or where()
    out = Path(out).resolve()  # Godot runs in the spectator's folder
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    data = (json.dumps(monitor_frame(reply) if kind == MONITOR else frame(reply)) + "\n").encode("utf-8")
    if at == "g16":
        from . import WORLD_SSH_KEY, WORLD_SSH_KNOWN_HOSTS
        key = os.environ.get("AETHER_WORLD_RENDER_SSH_KEY", WORLD_SSH_KEY)
        hosts = os.environ.get("AETHER_WORLD_RENDER_SSH_KNOWN_HOSTS", WORLD_SSH_KNOWN_HOSTS)
        run = subprocess.run(g16_argv(kind, size, key=key, known_hosts=hosts), input=data, capture_output=True,
                             timeout=timeout)
        if run.returncode != 0 or not run.stdout.startswith(PNG) or len(run.stdout) > MAX_PNG:
            raise RuntimeError(f"no picture from the G16 (exit {run.returncode}): "
                               f"{run.stderr.decode('utf-8', 'replace')[-400:]}")
        out.write_bytes(run.stdout)
        return out
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "frame.json"
        path.write_bytes(data)
        target = Path(tmp) / "film" if kind == MONITOR else out
        if kind == MONITOR:
            target.mkdir()
        run = subprocess.run(mac_argv(kind, path, target, size, godot), capture_output=True, text=True,
                             timeout=timeout)
        if kind == MONITOR and (target / "frame-00000.png").exists():
            (target / "frame-00000.png").replace(out)
    if not out.exists():
        raise RuntimeError(f"no picture from the spectator (exit {run.returncode}): {run.stderr[-400:]}")
    return out


def picture(reply: dict, out: Path, godot: Path | None = None, timeout: float = 90.0,
            size: tuple[int, int] = (768, 768)) -> Path:
    """What she sees in the mirror (``render("mirror", ...)``)."""
    return render("mirror", reply, out, timeout=timeout, size=size, godot=godot)
