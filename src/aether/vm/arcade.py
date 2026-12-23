"""Arcade (M55, docs/m55.md), the host's half: the program her controller runs in, in the VM.

She writes ``act(frame, memory)``; it returns the keys to hold (a list of names, see ``KEYS``). The agent's
``arcade.run`` starts the program built here, sends it a frame every tick and holds the keys it answers. Her code
runs only in the VM, never on the host. Standard library only.
"""

from __future__ import annotations

import re

# what the agent lets a controller hold (agent.py ARCADE_KEYS), as she names them
KEYS = ("Left", "Right", "Up", "Down", "space", "Return", "Escape", "Shift_L", "Control_L", "Alt_L", "Tab",
        "BackSpace", *"abcdefghijklmnopqrstuvwxyz0123456789")
MAX_CODE = 8000

FRAME_HELP = """frame.w, frame.h: the size (256 x 192: the 1024 x 768 screen, every 4th pixel); frame.tick, frame.time
(seconds since the start); frame.held: the keys held now. frame.pixel(x, y) -> (r, g, b), x 0..w-1 left to right,
y 0..h-1 top to bottom. frame.find((r, g, b), tol=40, step=2, box=None) -> [(x, y), ...] the points of about that
colour (box = (x0, y0, x1, y1)); frame.mean(box) -> (r, g, b); frame.rgb: the raw bytes, 3 a pixel, row by row.
memory is a dict kept from tick to tick (and empty at the start of each run). Return a list of keys to hold, from:
Left Right Up Down space Return Escape Shift_L Control_L Alt_L Tab BackSpace, a-z, 0-9. A key not in the list
is released. print() goes to your log, which you see after the run."""

PRELUDE = r'''import json as _json, sys as _sys
_OUT, _IN = _sys.stdout, _sys.stdin.buffer
_sys.stdout = _sys.stderr   # her print() goes to the log, never into the key replies


class Frame:
    def __init__(self, w, h, rgb, tick, time, held):
        self.w, self.h, self.rgb, self.tick, self.time, self.held = w, h, rgb, tick, time, held

    def pixel(self, x, y):
        x, y = min(max(int(x), 0), self.w - 1), min(max(int(y), 0), self.h - 1)
        i = (y * self.w + x) * 3
        return self.rgb[i], self.rgb[i + 1], self.rgb[i + 2]

    def find(self, color, tol=40, step=2, box=None):
        x0, y0, x1, y1 = box or (0, 0, self.w, self.h)
        r0, g0, b0 = color
        rgb, w, out = self.rgb, self.w, []
        for y in range(max(0, int(y0)), min(self.h, int(y1)), step):
            base = y * w * 3
            for x in range(max(0, int(x0)), min(w, int(x1)), step):
                i = base + x * 3
                if abs(rgb[i] - r0) + abs(rgb[i + 1] - g0) + abs(rgb[i + 2] - b0) <= tol:
                    out.append((x, y))
        return out

    def mean(self, box=None):
        x0, y0, x1, y1 = box or (0, 0, self.w, self.h)
        n = r = g = b = 0
        for y in range(max(0, int(y0)), min(self.h, int(y1)), 2):
            for x in range(max(0, int(x0)), min(self.w, int(x1)), 2):
                i = (y * self.w + x) * 3
                r += self.rgb[i]; g += self.rgb[i + 1]; b += self.rgb[i + 2]; n += 1
        return (r // n, g // n, b // n) if n else (0, 0, 0)

'''

LOOP = r'''

def _main():
    memory, errors = {}, 0
    while True:
        head = _IN.readline()
        if not head:
            break
        h = _json.loads(head)
        n = h["w"] * h["h"] * 3
        rgb = _IN.read(n)
        if len(rgb) < n:
            break
        try:
            keys = act(Frame(h["w"], h["h"], rgb, h["tick"], h["time"], h["held"]), memory)
        except Exception as exc:
            errors += 1
            if errors <= 3:
                print("tick", h["tick"], type(exc).__name__, exc)
            keys = []
        if isinstance(keys, str):
            keys = [keys]
        _OUT.write(_json.dumps([str(k) for k in (keys or [])][:8]) + "\n")
        _OUT.flush()


_main()
'''


def program(code: str) -> str:
    """Her controller between the frame reader and the loop."""
    return f"{PRELUDE}\n# ---- her controller\n{code}\n# ---- the loop\n{LOOP}"


def controller(text: str) -> str | None:
    """The controller in a reply: its last ```python block defining act, at most MAX_CODE characters."""
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text or "", re.S)
    blocks = [b for b in blocks if re.search(r"^def act\s*\(", b, re.M)]
    if not blocks or len(blocks[-1]) > MAX_CODE:
        return None
    return blocks[-1]
