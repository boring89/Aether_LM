"""Pixel screens without the LLM (M10): OCR, then the same rules as text screens.

``ImageScreenAnalyzer`` implements the Eye's ``Analyzer`` protocol for
``kind="pixels"`` frames. Vision OCR turns the picture into rows of text;
the rows are fed to ``TextScreenAnalyzer``, so a screenshot of the desktop
yields the same Scene (app, title, status, files, messages) as its text frame.
Element positions are then moved to the pixel centres of the matching text,
so they can be clicked on a pixel screen.
"""

from __future__ import annotations

import dataclasses
import re
import statistics
import tempfile
import unicodedata
from pathlib import Path

from ..eye.scene import Element, Scene, TextScreenAnalyzer
from ..hal import Frame
from .vision import TextLine, VisionKit


def rows_of(lines: list[TextLine]) -> list[list[TextLine]]:
    """Group OCR lines into screen rows by their vertical position."""
    if not lines:
        return []
    tolerance = statistics.median(l.h for l in lines) * 0.5
    rows: list[list[TextLine]] = []
    for line in sorted(lines, key=lambda l: l.y + l.h / 2):
        centre = line.y + line.h / 2
        if rows and abs(centre - (rows[-1][0].y + rows[-1][0].h / 2)) <= tolerance:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [sorted(row, key=lambda l: l.x) for row in rows]


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).rstrip("|").strip()
    return re.sub(r"\s+\((\d+)\)", r"(\1)", text)          # "Mail (1)" -> "Mail(1)"


def row_text(row: list[TextLine], columns_per_unit: float, margin: float = 0.0) -> str:
    """Rebuild a row with its indentation and gaps, in character columns."""
    out, end = "", margin
    for line in row:
        gap = round((line.x - end) * columns_per_unit)
        out += " " * (max(gap, 1) if out else max(gap, 0)) + _clean(line.text)
        end = line.x + line.w
    return out


class ImageScreenAnalyzer:
    """English-first OCR: the desktop's UI text is English, and Chinese-first
    recognition was measured to garble it (full-width brackets, dropped letters).
    Chinese inside documents is then read less reliably; see docs/m10.md."""

    def __init__(self, vision: VisionKit | None = None, text: TextScreenAnalyzer | None = None,
                 languages: tuple[str, ...] = ("en-US", "zh-Hant")):
        self.vision = vision or VisionKit()
        self.text = text or TextScreenAnalyzer()
        self.languages = languages

    def analyze(self, frame: Frame) -> Scene:
        if frame.kind == "text":
            return self.text.analyze(frame)
        if frame.kind != "pixels" or not frame.image:
            raise ValueError("ImageScreenAnalyzer needs a pixel frame with an image")
        with tempfile.TemporaryDirectory(prefix="aether-screen-") as tmp:
            path = Path(tmp) / "screen.png"
            path.write_bytes(frame.image)
            ocr = [l for l in self.vision.ocr(path, self.languages) if l.confidence >= 0.3]

        widths = [len(l.text) / l.w for l in ocr if l.w > 0 and len(l.text) >= 4]
        per_unit = statistics.median(widths) if widths else 80.0
        margin = min((l.x for l in ocr), default=0.0)
        grouped = rows_of(ocr)
        status = [g for g in grouped if _clean(g[0].text).lower().startswith("status")]
        grouped = [g for g in grouped if g not in status]
        # Row numbers from positions: the smallest gap between rows is one row; missing rows were blank.
        centres = [g[0].y + g[0].h / 2 for g in grouped]
        gaps = [b - a for a, b in zip(centres, centres[1:]) if b - a > 0]
        pitch = min(gaps) if gaps else 1.0
        lines: list[str] = []
        for group, centre in zip(grouped, centres):
            index = round((centre - centres[0]) / pitch)
            lines += [""] * (index - len(lines))
            lines.append(row_text(group, per_unit, margin))
        if len(lines) > 2 and not lines[2].strip("-_ "):
            lines[2] = "-" * 8                                # the rule under the title
        else:
            lines.insert(2, "-" * 8)
        if status:
            text = " ".join(_clean(l.text) for l in status[-1])
            lines.append(re.sub(r"^status\s*:?\s*", "status: ", text))
        scene = self.text.analyze(Frame(kind="text", width=frame.width, height=frame.height, number=frame.number,
                                        lines=tuple(lines), focus=frame.focus, timestamp=frame.timestamp))
        body = scene.body
        if scene.app == "Notes" and body and body[-1].endswith(("_", "-")):
            body = body[:-1] + (body[-1][:-1].rstrip(),)      # the drawn text cursor, read as _ or -
        return dataclasses.replace(scene, body=tuple(b for b in body),
                                   elements=tuple(self._place(e, ocr, frame) for e in scene.elements))

    @staticmethod
    def _place(element: Element, ocr: list[TextLine], frame: Frame) -> Element:
        for line in ocr:
            start = line.text.find(element.text)
            if start < 0:
                continue
            share = (start + len(element.text) / 2) / max(1, len(line.text))
            x = round((line.x + line.w * share) * frame.width)
            y = round((line.y + line.h / 2) * frame.height)
            return dataclasses.replace(element, x=x, y=y)
        return element


class DesktopAnalyzer:
    """Any pixel desktop (the VM's X11 session), without the LLM.

    - app and document come from the focused window's title
      ("notes.txt - Mousepad" -> app "Mousepad", title "notes.txt");
    - the body is the OCR'd text, top to bottom;
    - a line that reads like an alarm (error, failed, denied…) becomes the status,
      so the Eye's importance table flags dialogs the same way as on the text desktop;
    - every text is an element at its pixel position.
    """

    def __init__(self, pixels=None):
        """``pixels``: given a frame whose image was left out (frames published on the DMZ carry
        only its size), return the same frame with its pixels; e.g. the driver's latest capture."""
        self.pixels = pixels

    def analyze(self, frame: Frame) -> Scene:
        from ..eye.scene import _ALARM
        from ..hal.components import read_pixels

        if frame.kind != "pixels":
            return TextScreenAnalyzer().analyze(frame)
        if not isinstance(frame.image, bytes) and self.pixels is not None:
            frame = self.pixels(frame) or frame
        if not isinstance(frame.image, bytes):
            return Scene(frame.number, frame.timestamp, "", frame.focus)
        words = read_pixels(frame)
        title, app = frame.focus.strip(), frame.focus.strip()
        if " - " in title:
            title, app = title.rsplit(" - ", 1)
        title = title.lstrip("*").strip().rsplit("/", 1)[-1]
        alarms = [text for text, *_ in words if _ALARM.search(text)]
        elements = tuple(Element("text", text, x + w // 2, y) for text, x, y, w in words)
        return Scene(frame.number, frame.timestamp, app, title, alarms[0] if alarms else "", None,
                     tuple(text for text, *_ in words), elements)
