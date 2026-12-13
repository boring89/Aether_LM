"""A scene as the few lines of text the model reads (M40, 12-13).

One thing per line, numbered: ``#4 field "Name:" (focused, empty)``, ``#7 icon ? (top right, 1st of 3)``,
``#3 object white triangle (r5c4)``; a line is at most 80 characters, but a text's or a field's holds its whole
text (up to 100, as M39's lines). Headers (a window, an open menu, a grid) are shown unnumbered above what
they hold. No pixel value is ever written: she acts by number and the host keeps the points.

Over the budget (about 2400 characters, ~600 tokens) things are left out in this order: regions, unnamed icons
repeated outside the topmost panel, other unnamed icons, then whatever lies outside the focused area; the text of
the focused area goes last (12-13: a terminal task needs every line of the terminal). The view then ends with
``(+N more not shown)``; what is not shown keeps its number and can still be clicked.
"""

from __future__ import annotations

import re

from .rules import centre, holds
from .scene import HEADERS, MAX_TEXT, Element, Scene

BUDGET = 2400
MAX_LINE = 80
ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}
CELL = re.compile(r"r\d+c\d+")


def _quote(text: str, room: int) -> str:
    text = text.replace('"', "'")
    if len(text) > room:
        text = text[:max(1, room - 3)] + "..."
    return f'"{text}"'


def _what(e: Element) -> str:
    """The words for a thing with no text: its name, a guess with "?", or "?" alone."""
    if e.name:
        return e.name
    if e.guess:
        return f"{e.guess}?"
    return "?"


def _body(e: Element, room: int) -> str:
    if e.kind == "icon":
        return f"icon {_what(e)}"
    if e.kind == "object":
        return f"object {e.name or (e.guess + '?' if e.guess else e.extra.get('look') or e.text or '?')}"
    if e.kind == "region":
        return f"region {e.text}"
    if e.kind == "button" and not e.text:
        return f"button icon {_what(e)}"
    if e.kind == "field" and e.extra.get("value") and e.text != e.extra.get("value"):
        return f"field {_quote(e.text, room // 2)} holding {_quote(e.extra['value'], room // 2)}"
    return f"{e.kind} {_quote(e.text, room)}"


def _where(e: Element) -> str:
    """Where a thing is, for the things whose words alone do not tell them apart, and anything on a board by its
    cell (12-13, review: a digit in a minesweeper's cell)."""
    if e.kind in ("icon", "object", "region") or (e.kind == "button" and not e.text) or CELL.fullmatch(e.at):
        return e.at
    return ""


def line(e: Element, nth: str = "") -> str:
    if e.kind == "window":
        out = f"window {_quote(e.text, 60)}" + (" (focused)" if "focused" in e.state else "")
    elif e.kind == "menu":
        out = f"menu {_quote(e.text, 60)}"
    elif e.kind == "grid":
        cols, rows = e.text.split("x")
        out = f"grid {e.text} (cells r1c1 top-left to r{rows}c{cols})"
    else:
        notes = [s for s in e.state]
        where = _where(e)
        tail = ", ".join(x for x in [where, nth] if x)
        bits = ", ".join(notes + ([tail] if tail else []))
        head = f"#{e.id} "
        if e.kind in ("text", "field"):
            # 12-13 (review): a text's whole line (as M39's lines had it, up to 100 characters; a terminal's command
            # and its output), and a field's label and value each in full: the budget, not the line, bounds them
            body = _body(e, 2 * (MAX_TEXT + 2) if e.kind == "field" else MAX_TEXT + 2)
            return head + body + (f" ({bits})" if bits else "")
        room = MAX_LINE - len(head) - len(bits) - 16
        out = head + _body(e, max(12, room)) + (f" ({bits})" if bits else "")
    return out[:MAX_LINE]


def _numbered(scene: Scene) -> list[str]:
    """Each element's line, with "1st of 3" added where lines would otherwise be the same."""
    things = scene.numbered()
    plain = {e.id: line(e) for e in things}
    counts: dict[str, list[int]] = {}
    for e in things:
        counts.setdefault(plain[e.id].split(" ", 1)[1], []).append(e.id)
    out = {}
    for e in things:
        same = counts[plain[e.id].split(" ", 1)[1]]
        if len(same) > 1:
            k = same.index(e.id) + 1
            out[e.id] = line(e, f"{ORDINALS.get(k, f'{k}th')} of {len(same)}")
        else:
            out[e.id] = plain[e.id]
    return out


def _focus_area(scene: Scene):
    if scene.top is not None:
        return scene.top
    focused = [e for e in scene.elements if e.kind == "window" and "focused" in e.state]
    if focused:
        return focused[0].box
    windows = [e for e in scene.elements if e.kind == "window"]
    return windows[-1].box if len(windows) == 1 else (0, 0, scene.w, scene.h)


def _drop_rank(e: Element, scene: Scene, area, repeats: set[int]) -> int:
    """Lower is left out first."""
    in_top = scene.top is not None and holds(scene.top, centre(e.box))
    unnamed = e.kind == "icon" and not e.name
    if e.kind == "region":
        return 0
    if unnamed and e.id in repeats and not in_top:
        return 1
    if unnamed:
        return 2
    if not holds(area, centre(e.box)):
        return 3 if e.kind == "text" else 4
    return 5 if e.kind != "text" else 6


def render(scene: Scene, budget: int = BUDGET) -> str:
    lines = _numbered(scene)
    headers = [line(e) for e in scene.elements if e.kind in HEADERS]
    things = scene.numbered()
    total = sum(len(t) + 1 for t in headers) + sum(len(lines[e.id]) + 1 for e in things)
    shown = {e.id for e in things}
    if total > budget:
        repeats = {e.id for e in things if "of" in lines[e.id].rsplit("(", 1)[-1]}
        area = _focus_area(scene)
        order = sorted(things, key=lambda e: (_drop_rank(e, scene, area, repeats), -e.id))
        for e in order:
            if total <= budget - 30:
                break
            shown.discard(e.id)
            total -= len(lines[e.id]) + 1
    out = []
    hidden = len(things) - len(shown) + scene.more
    for e in scene.elements:
        if e.kind in HEADERS:
            out.append(line(e))
        elif e.id in shown:
            out.append(lines[e.id])
    if hidden:
        out.append(f"(+{hidden} more not shown)")
    return "\n".join(out)
