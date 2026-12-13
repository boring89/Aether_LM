"""Look-words for pictures no word names yet (M40, 12-13, field test).

Every unnamed icon was "icon ?": three window buttons, a tab's close mark, a play button and a red unsaved dot all
read the same, so the 9B could not guess close, play or search on first sight. Here a picture gets plain words for
how it is drawn, from the helper's ink grid (eyes.swift ``inkMask``: an 8x8 grid over the ink's own box, the share
of ink in each cell, the ink's colour, and the plate it sits on): "x-mark", "plus", "triangle pointing right",
"ring with handle", "three lines", "low line", "hollow square", "red dot". They describe the drawing, never what it
does, and know no app: a person names a magnifier "search" from the drawing, and so may she. Her own word, when the
vocabulary has one, is said instead (render.py).

The rules are about cells: an x-mark has ink in its four corners and its centre and none at the middle of its sides;
a plus the reverse; a triangle's width grows steadily one way; a ring is empty in the middle and at its corners.
Thresholds were set on the drawn toolbar (scene C), the dialogs (D, P3) and the G16's window and tab buttons.
"""

from __future__ import annotations

from .rules import colour_word, saturated


def grid(mask: str) -> list[list[float]] | None:
    """The helper's 64 digits as 8 rows of shares (0 to 0.9)."""
    if len(mask) != 64 or not mask.isdigit():
        return None
    return [[int(mask[r * 8 + c]) / 10 for c in range(8)] for r in range(8)]


def _mean(values) -> float:
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def _cells(g, rows, cols) -> float:
    return _mean(g[r][c] for r in rows for c in cols)


def _rising(p: list[float]) -> bool:
    """Grows steadily from one end to the other (a triangle's widths): narrow first, wide last, few steps back."""
    back = sum(1 for a, b in zip(p, p[1:]) if b < a - 0.15)
    return _mean(p[:2]) <= 0.45 and _mean(p[-2:]) >= 0.7 and p[-1] - p[0] >= 0.4 and back == 0


def _even(p: list[float]) -> bool:
    """About the same at both ends (the other axis of a triangle pointing one way)."""
    return abs(_mean(p[:3]) - _mean(p[-3:])) <= 0.2


def _bands(p: list[float]) -> int:
    """How many separate runs of ink across (rows of three lines: 3)."""
    count, inside = 0, False
    for v in p:
        if v >= 0.5 and not inside:
            count, inside = count + 1, True
        elif v <= 0.2:
            inside = False
    return count


def shape(g, w: int, h: int) -> str:
    """The word for an ink grid ``g`` over an ink box ``w`` x ``h`` pixels, or "" when none fits."""
    rows = [_mean(r) for r in g]
    cols = [_mean(g[r][c] for r in range(8)) for c in range(8)]
    fill = _mean(rows)
    corners = [g[0][0], g[0][7], g[7][0], g[7][7]]
    mids = [_cells(g, [0], [3, 4]), _cells(g, [7], [3, 4]), _cells(g, [3, 4], [0]), _cells(g, [3, 4], [7])]
    centre = _cells(g, [3, 4], [3, 4])
    if w >= 2.5 * h:
        return "three lines" if _bands(rows) == 3 and h >= 5 else "line"
    if h >= 2.5 * w:
        return "upright line"
    if _bands(rows) == 3 and min(rows[i] for i in range(8) if rows[i] >= 0.5) >= 0.6:
        return "three lines"
    if min(corners) >= 0.5 and max(mids) <= 0.25 and centre >= 0.5:
        return "x-mark"
    arms = min(_cells(g, [3, 4], [1]), _cells(g, [3, 4], [6]), _cells(g, [1], [3, 4]), _cells(g, [6], [3, 4]))
    if max(corners) <= 0.15 and min(mids) >= 0.3 and centre >= 0.4 and arms >= 0.3 and fill <= 0.6:
        return "plus"
    if fill >= 0.9:
        return "square" if 0.8 <= w / h <= 1.25 else "block"
    if fill >= 0.6 and max(corners) <= 0.6 and centre >= 0.9 and min(mids) >= 0.8 and 0.75 <= w / h <= 1.33:
        return "dot" if max(w, h) <= 12 else "disc"
    ring = min(_cells(g, [0], [2, 3, 4, 5]), _cells(g, [2, 3, 4, 5], [0]))
    if (g[7][7] >= 0.3 and g[6][7] + g[7][6] + g[7][7] >= 0.6 and max(g[0][0], g[0][7], g[7][0]) <= 0.2
            and _cells(g, [2, 3], [2, 3]) <= 0.25 and _cells(g, [0], [2, 3, 4]) >= 0.4
            and _cells(g, [2, 3, 4], [0]) >= 0.4):
        return "ring with handle"
    if min(_mean(g[0]), _mean(g[7]), cols[0], cols[7]) >= 0.6 and min(corners) >= 0.5 and centre <= 0.15:
        return "hollow square"
    if max(corners) <= 0.3 and ring >= 0.4 and min(mids) >= 0.4:
        inner = _cells(g, [3, 4], [3, 4])
        if inner <= 0.2 and _cells(g, range(2, 6), range(2, 6)) <= 0.25:
            return "ring"
        if inner >= 0.6 and min(_cells(g, [2], [2, 3, 4, 5]), _cells(g, [5], [2, 3, 4, 5])) <= 0.4:
            return "ring with dot"
        return "ring with mark"
    if 0.25 <= fill <= 0.75:
        for p, q, words in ((rows, cols, ("up", "down")), (cols, rows, ("left", "right"))):
            if _rising(p) and _even(q):
                return f"triangle pointing {words[0]}"
            if _rising(p[::-1]) and _even(q):
                return f"triangle pointing {words[1]}"
    if (g[0][7] + g[1][7] >= 0.8 and g[0][0] <= 0.1 and g[7][0] <= 0.1 and g[7][7] <= 0.1
            and _cells(g, [6, 7], [3, 4]) >= 0.5):
        return "tick"
    return ""


def look(cand: dict | None) -> str:
    """Plain words for how a candidate picture is drawn (its ink, or its plate when nothing is drawn on it), with
    its colour when that is a strong one ("red dot"); "" when nothing fits."""
    if not cand:
        return ""
    plate, inside = cand.get("pl"), cand.get("pf")
    g = grid(cand.get("m") or "")
    if g is None:
        if plate is None:
            return ""
        filled = max(abs(a - b) for a, b in zip(plate, inside or plate)) <= 40
        word = "square" if filled else "empty square"
        return f"{colour_word(plate)} {word}" if filled and saturated(plate) else word
    w, h = (cand.get("mb") or [0, 0, 1, 1])[2:]
    word = shape(g, max(1, w), max(1, h))
    if not word:
        return ""
    if word == "line":
        word = _height(cand, word)
    colour = cand.get("mc")
    return f"{colour_word(colour)} {word}" if colour and saturated(colour) else word


def _height(cand: dict, word: str) -> str:
    """A flat line low in its box ("low line": a minimise button) or high in it."""
    y, h = cand["y"], cand["h"]
    mb = cand["mb"]
    middle = (mb[1] + mb[3] / 2 - y) / max(1, h)
    return f"low {word}" if middle >= 0.6 else f"high {word}" if middle <= 0.35 else word
