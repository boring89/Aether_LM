"""Hearing without the LLM (M10): a speech detector and Whisper transcription.

``speech_ratio`` is a plain energy detector on 16 kHz mono PCM (stdlib only),
so silence and noise never reach a model. Speech goes to whisper.cpp's
``whisper-cli`` with a local ggml model. ffmpeg (already installed) converts
any input to 16 kHz WAV first.
"""

from __future__ import annotations

import array
import math
import re
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

from .vision import PerceptionError


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    seconds: float


def to_wav(source: str | Path, target: str | Path) -> Path:
    done = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(source), "-ac", "1",
                           "-ar", "16000", "-sample_fmt", "s16", str(target)], capture_output=True, text=True,
                          timeout=120)
    if done.returncode != 0:
        raise PerceptionError("DECODE_FAILED", done.stderr.strip()[-300:])
    return Path(target)


def speech_ratio(wav: str | Path, frame_ms: int = 30, threshold_db: float = -40.0) -> tuple[float, float]:
    """(share of frames louder than the threshold, duration in seconds) of a 16-bit mono WAV."""
    with wave.open(str(wav), "rb") as fh:
        if fh.getsampwidth() != 2 or fh.getnchannels() != 1:
            raise PerceptionError("BAD_AUDIO", "expected 16-bit mono WAV")
        rate = fh.getframerate()
        samples = array.array("h", fh.readframes(fh.getnframes()))
    size = max(1, rate * frame_ms // 1000)
    frames = [samples[i:i + size] for i in range(0, len(samples), size)]
    loud = 0
    for frame in frames:
        if not frame:
            continue
        rms = math.sqrt(sum(s * s for s in frame) / len(frame)) / 32768
        if rms > 0 and 20 * math.log10(rms) > threshold_db:
            loud += 1
    return (loud / len(frames) if frames else 0.0), len(samples) / rate


class Whisper:
    def __init__(self, model: Path | None = None, cli: str | None = None, timeout: float = 300.0):
        from aether.config import settings

        self.model = Path(model or settings.WHISPER_MODEL)
        self.cli = cli or settings.WHISPER_CLI
        self.timeout = timeout

    def available(self) -> bool:
        return self.model.exists() and shutil.which(self.cli) is not None

    def transcribe(self, wav: str | Path, language: str = "auto") -> Transcript:
        if not self.available():
            raise PerceptionError("UNAVAILABLE", f"needs {self.cli} and {self.model}")
        with tempfile.TemporaryDirectory(prefix="aether-whisper-") as tmp:
            prefix = Path(tmp) / "out"
            done = subprocess.run([self.cli, "-m", str(self.model), "-f", str(wav), "-l", language, "-otxt",
                                   "-of", str(prefix)], capture_output=True, text=True, timeout=self.timeout)
            if done.returncode != 0:
                raise PerceptionError("WHISPER_FAILED", done.stderr.strip()[-300:])
            text = prefix.with_suffix(".txt").read_text(encoding="utf-8").strip()
        detected = re.search(r"auto-detected language: (\w+)", done.stderr)
        with wave.open(str(wav), "rb") as fh:
            seconds = fh.getnframes() / fh.getframerate()
        return Transcript(" ".join(text.split()), detected.group(1) if detected else language, seconds)


def say(text: str, target: str | Path, voice: str | None = None) -> Path:
    """Speech from macOS's built-in ``say``, as 16 kHz WAV: test audio without any download."""
    with tempfile.TemporaryDirectory(prefix="aether-say-") as tmp:
        aiff = Path(tmp) / "speech.aiff"
        command = ["say", "-o", str(aiff)] + (["-v", voice] if voice else []) + [text]
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise PerceptionError("SAY_FAILED", done.stderr.strip()[-300:])
        return to_wav(aiff, target)
