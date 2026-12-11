"""On-device hearing through macOS's SoundAnalysis and AVFoundation (M31): what a sound is, and when.

The Swift helper (hearing.swift) is compiled on first use with the Command Line Tools' swiftc, exactly as
the vision helper is. No model is downloaded: Apple's built-in sound classifier (about 300 classes, from
speech and birdsong to cellos and rain) ships with the OS, and nothing leaves the machine.

``listen`` is the reflex layer for sound, the counterpart of ``VisionKit.look``: one pass over a file gives
its labels averaged over time, a timeline of what was heard when, a loudness curve and a small label
vector that the sound library uses to tell the familiar from the new. ``cut`` keeps the first seconds of a
file as PCM, because ``afconvert`` (which encodes the library's AAC files) can skip a start but cannot
stop early.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

from aether.perception.vision import PerceptionError

SOURCE = Path(__file__).with_name("hearing.swift")


def default_binary() -> Path:
    # read from settings without adding to it: DATA_DIR is the one thing it already knows
    from aether.config.settings import DATA_DIR

    return Path(os.environ.get("AETHER_HEARING_BIN", DATA_DIR / "bin" / "aether-hearing"))


class HearingKit:
    _lock = threading.Lock()

    def __init__(self, binary: Path | None = None, timeout: float = 60.0):
        self.binary = Path(binary or default_binary())
        self.timeout = timeout

    @staticmethod
    def available() -> bool:
        return shutil.which("swiftc") is not None or Path("/usr/bin/swiftc").exists()

    def ensure(self) -> Path:
        with self._lock:
            if self.binary.exists() and self.binary.stat().st_mtime >= SOURCE.stat().st_mtime:
                return self.binary
            self.binary.parent.mkdir(parents=True, exist_ok=True)
            built = subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(self.binary)],
                                   capture_output=True, text=True, timeout=600)
            if built.returncode != 0:
                raise PerceptionError("BUILD_FAILED", built.stderr.strip()[-500:])
            return self.binary

    def _run(self, *args: str) -> dict:
        try:
            done = subprocess.run([str(self.ensure()), *args], capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise PerceptionError("TIMEOUT", f"hearing took longer than {self.timeout:.0f}s") from exc
        if done.returncode != 0:
            raise PerceptionError("HEARING_FAILED", done.stderr.strip()[-300:])
        return json.loads(done.stdout)

    def info(self, audio: str | Path) -> dict:
        """``{"duration": s, "sample_rate": Hz, "channels": n, "frames": n}``."""
        return self._run("info", str(audio))

    def listen(self, audio: str | Path) -> dict:
        """One pass, about 0.1 s per minute of sound: ``duration``; ``labels``, the top six averaged over
        the file; ``timeline``, the top label per ~1 s window merged while it stays the same (at most 20);
        ``loudness``, 20 RMS values (0..1) over time; ``peak`` (0..1); ``vector``, {label: confidence}
        for the classes that stood out, to tell the familiar from the new; ``windows`` analysed."""
        return self._run("listen", str(audio))

    def cut(self, audio: str | Path, out: str | Path, seconds: float = 30.0) -> Path:
        """The first ``seconds`` of a file as 16-bit PCM (.caf, .wav or .aiff, by ``out``'s extension)."""
        self._run("cut", str(audio), str(out), f"{float(seconds):.3f}")
        return Path(out)
