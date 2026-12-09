"""On-device vision through macOS's Vision framework (M10): OCR and image classification.

The Swift helper (vision.swift) is compiled on first use with the Command Line
Tools' swiftc, which is built into macOS developer setups. No model is
downloaded: Vision's models ship with the OS, and nothing leaves the machine.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

SOURCE = Path(__file__).with_name("vision.swift")


class PerceptionError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TextLine:
    text: str
    confidence: float
    x: float          # fractions of the image, origin top-left
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class Label:
    label: str
    confidence: float


class VisionKit:
    _lock = threading.Lock()

    def __init__(self, binary: Path | None = None, timeout: float = 30.0):
        from aether.config.settings import VISION_BIN

        self.binary = Path(binary or VISION_BIN)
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
            raise PerceptionError("TIMEOUT", f"vision took longer than {self.timeout:.0f}s") from exc
        if done.returncode != 0:
            raise PerceptionError("VISION_FAILED", done.stderr.strip()[-300:])
        return json.loads(done.stdout)

    def ocr(self, image: str | Path, languages: tuple[str, ...] = ("zh-Hant", "zh-Hans", "en-US")) -> list[TextLine]:
        lines = self._run("ocr", str(image), ",".join(languages))["lines"]
        lines = [TextLine(l["text"], l["confidence"], l["x"], l["y"], l["w"], l["h"]) for l in lines]
        return sorted(lines, key=lambda l: (round(l.y, 2), l.x))

    def classify(self, image: str | Path, top: int = 5) -> list[Label]:
        return [Label(l["label"], l["confidence"]) for l in self._run("classify", str(image), str(top))["labels"]]

    def look(self, image: str | Path) -> dict:
        """The reflex layer (M28), one pass in about 0.3 s: size, labels, attention and object boxes
        (fractions, origin top-left), a 768-number feature print, faces, a quick read of any text,
        brightness and colourfulness (0..1)."""
        return self._run("look", str(image))

    def crop(self, image: str | Path, out: str | Path, box: tuple[float, float, float, float] = (0, 0, 1, 1),
             max_side: int = 768) -> Path:
        """A region of an image (fractions, origin top-left) scaled to at most ``max_side``, as PNG."""
        x, y, w, h = box
        self._run("crop", str(image), str(out), f"{x:.4f}", f"{y:.4f}", f"{w:.4f}", f"{h:.4f}", str(int(max_side)))
        return Path(out)

    def render(self, text: str, out: str | Path, width: int = 800, height: int = 400, font_size: float = 14,
               workdir: Path | None = None) -> Path:
        """Draw text (and ``@circle``/``@rect`` shapes) into a PNG: test images without any download."""
        source = Path(out).with_suffix(".txt")
        source.write_text(text, encoding="utf-8")
        self._run("render", str(source), str(out), str(width), str(height), str(font_size))
        source.unlink()
        return Path(out)
