"""M52: what the mirror shows her, as a picture drawn on the Mac.

The world server draws nothing (M50). When she looks in the mirror, the world's ``state`` (the same answer a
spectator gets) is enough to draw her: the spectator's ``--mirror-shot`` mode puts her, standing at rest and
dressed as her look says, in front of the mirror nearest to her, and draws her from where her own eyes would
see the reflection, turned left for right as a mirror does. No words are drawn on it.

``picture`` runs Godot on this machine for about two seconds and needs a screen (it renders with the GPU).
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


def frame(reply: dict) -> dict:
    """The one frame the spectator draws, from a ``state`` answer (or a ``Replay.at`` result)."""
    return {"state": reply["state"], "time": reply["time"], "weather": reply["weather"], "agent": reply.get("agent")}


def picture(reply: dict, out: Path, godot: Path | None = None, timeout: float = 60.0,
            size: tuple[int, int] = (768, 768)) -> Path:
    """Draw the mirror's picture of her into ``out`` (PNG). Raises ``RuntimeError`` when Godot made none."""
    out = Path(out).resolve()  # Godot runs in the spectator's folder
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "frame.json"
        path.write_text(json.dumps(frame(reply)) + "\n", "utf-8")
        argv = [str(godot or GODOT), "--path", str(SPECTATOR), "--resolution", f"{size[0]}x{size[1]}", "--",
                "--mirror-shot", str(path), "--out", str(out)]
        run = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if not out.exists():
        raise RuntimeError(f"no picture from the spectator (exit {run.returncode}): {run.stderr[-400:]}")
    return out
