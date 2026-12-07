"""The perception router (M10): the cheapest path that is confident enough.

    image  -> OCR (on-device Vision)            text found               -> done
           -> classify (on-device Vision)       a confident label        -> done
           -> Qwen vision (the LLM)              otherwise, or a question
    audio  -> energy detector                    silence / noise          -> done
           -> Whisper (on-device speech model)   speech                   -> done
    screen -> TextScreenAnalyzer rules (the Eye) every frame              -> done

Every percept records which path handled it and whether the LLM was used,
so "most perception needs no LLM" is measured, not claimed.
"""

from __future__ import annotations

import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .audio import Whisper, speech_ratio, to_wav
from .vision import Label, PerceptionError, VisionKit
from .vlm import VisionModel

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".heic", ".gif", ".tif", ".tiff", ".bmp", ".webp")
AUDIO_SUFFIXES = (".wav", ".mp3", ".m4a", ".aif", ".aiff", ".flac", ".ogg", ".caf")


def media_kind(path: str) -> str | None:
    suffix = Path(path).suffix.lower()
    return "image" if suffix in IMAGE_SUFFIXES else "audio" if suffix in AUDIO_SUFFIXES else None


@dataclass
class Percept:
    kind: str                      # image | audio | screen
    source: str
    handler: str                   # ocr | classify | vlm | silence | whisper | rules | none
    text: str = ""
    labels: list[dict] = field(default_factory=list)
    used_llm: bool = False
    confident: bool = True
    ms: int = 0
    detail: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


class PerceptionRouter:
    def __init__(self, vision: VisionKit | None = None, whisper: Whisper | None = None,
                 vlm: VisionModel | None = None, *, min_text_chars: int = 6, min_label: float = 0.85,
                 min_speech: float = 0.05):
        self.vision = vision or VisionKit()
        self.whisper = whisper or Whisper()
        self.vlm = vlm or VisionModel()
        self.min_text_chars = min_text_chars
        self.min_label = min_label
        self.min_speech = min_speech
        self.counts: Counter = Counter()

    # ------------------------------------------------------------------

    def image(self, path: str | Path, question: str | None = None) -> Percept:
        started = time.monotonic()
        lines = [l for l in self.vision.ocr(path) if l.confidence >= 0.3]
        text = "\n".join(l.text for l in lines)
        if question is None and len(text.replace(" ", "")) >= self.min_text_chars:
            return self._done(Percept("image", str(path), "ocr", text, detail={"lines": len(lines)}), started)

        labels = self.vision.classify(path)
        top = labels[0] if labels else Label("", 0.0)
        label_dicts = [{"label": l.label, "confidence": round(l.confidence, 3)} for l in labels]
        if question is None and top.confidence >= self.min_label:
            return self._done(Percept("image", str(path), "classify", text, label_dicts), started)

        if self.vlm.available():
            answer = self.vlm.describe(path, question or "Describe this image in one or two sentences.")
            combined = answer + (f"\n(text in the image: {text})" if text else "")
            return self._done(Percept("image", str(path), "vlm", combined, label_dicts, used_llm=True), started)
        return self._done(Percept("image", str(path), "classify", text, label_dicts, confident=False,
                                  detail={"note": "low confidence and no vision model available"}), started)

    def audio(self, path: str | Path, language: str = "auto") -> Percept:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="aether-audio-") as tmp:
            wav = to_wav(path, Path(tmp) / "in.wav")
            ratio, seconds = speech_ratio(wav)
            detail = {"seconds": round(seconds, 2), "speech_ratio": round(ratio, 3)}
            if ratio < self.min_speech:
                return self._done(Percept("audio", str(path), "silence", "", detail=detail), started)
            transcript = self.whisper.transcribe(wav, language)
        detail["language"] = transcript.language
        return self._done(Percept("audio", str(path), "whisper", transcript.text, detail=detail,
                                  confident=bool(transcript.text)), started)

    def file(self, path: str | Path, question: str | None = None) -> Percept:
        kind = media_kind(str(path))
        if kind == "image":
            return self.image(path, question)
        if kind == "audio":
            return self.audio(path)
        raise PerceptionError("UNSUPPORTED", f"{Path(path).suffix or 'no suffix'} is neither image nor audio")

    def note_screen(self, frames: int = 1) -> None:
        """Frames the Eye analyzed with rules (no LLM)."""
        self.counts["rules"] += frames

    # ------------------------------------------------------------------

    def _done(self, percept: Percept, started: float) -> Percept:
        percept.ms = round((time.monotonic() - started) * 1000)
        self.counts[percept.handler] += 1
        return percept

    def stats(self) -> dict:
        total = sum(self.counts.values())
        llm = self.counts["vlm"]
        return {"by_handler": dict(self.counts), "total": total, "llm": llm,
                "llm_free_share": round(1 - llm / total, 4) if total else None}
