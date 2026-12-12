"""Small text helpers shared by components and drives."""

from __future__ import annotations

import re


def squeeze(output: str, head: int = 600, tail: int = 600) -> str:
    """What a program printed, shortened for a prompt: runs of one character (progress bars) cut to a few, then
    the beginning and the end. 12-12: the last 500 characters of a simulation were all '#', so the model was
    shown nothing real and described lines the program never printed."""
    text = re.sub(r"(.)\1{11,}", lambda m: m.group(1) * 8 + f"…(×{len(m.group(0))})", str(output or ""))
    if len(text) <= head + tail + 40:
        return text
    return text[:head] + f"\n…({len(text) - head - tail} characters left out)…\n" + text[-tail:]
