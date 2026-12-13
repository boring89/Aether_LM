"""Asking her sight for an icon's name (M40, 12-13): the one model call of the eyes, rare and budgeted.

The crop (upscaled 128 px, nearest neighbour, so the pixels stay sharp) goes to ``VisionModel`` with a short
question; only an answer of one to three plain words is kept. The budget (``EYES_NAMES_PER_DAY``) and the
choice of what to ask about live in ``Eyes.flush_names``; this only asks.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

QUESTION = "Name this small screen icon in 1-3 English words (e.g. close, search, folder). Only the words."


def clean_answer(text: str) -> str | None:
    """At most three lowercase words of [a-z0-9-], 24 characters in all; anything else is no answer."""
    words = re.sub(r"[.!\"'`*]", " ", str(text or "")).lower().split()
    if not 1 <= len(words) <= 3 or not all(re.fullmatch(r"[a-z0-9-]+", w) for w in words):
        return None
    name = " ".join(words)
    return name if len(name) <= 24 else None


class Namer:
    def __init__(self, model=None, timeout: float = 30.0):
        self._model = model
        self.timeout = timeout
        self.calls = 0

    @property
    def model(self):
        if self._model is None:
            from ..vlm import VisionModel
            self._model = VisionModel(timeout=self.timeout)
        return self._model

    def available(self) -> bool:
        try:
            return bool(self.model.available())
        except Exception:  # noqa: BLE001 - no sight is a plain "not now"
            return False

    def name(self, png: bytes) -> str | None:
        self.calls += 1
        with tempfile.TemporaryDirectory(prefix="aether-name-") as tmp:
            path = Path(tmp) / "icon.png"
            path.write_bytes(png)
            return clean_answer(self.model.describe(path, QUESTION))
