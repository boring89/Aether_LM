"""A scene as the few lines of text the model reads (M40, 12-13).

One thing per line, numbered: ``#1 field "Name:" (focused: typing goes here, empty)``, ``#6 item "Save" (Ctrl+S,
disabled)``, ``#3 object white triangle (r5c4)``; a line is at most 80 characters, but a text's or a field's holds
its whole text (up to 100, as M39's lines). Headers (a window, an open menu, a grid) are shown unnumbered right
above what they hold. No pixel value is ever written: she acts by number and the host keeps the points.

12-13 (field test): lines that would read the same are told apart by place ("leftmost", "upper row, middle"),
and by "1st of 3" only when their pictures are the same (one dHash): "1st of 3" said three copies of one thing
of a window's three different buttons. What lies behind a dialog in front is one unnumbered line.

Over the budget (about 2400 characters, ~600 tokens) things are left out in this order: regions, unnamed icons
repeated outside the topmost panel, other unnamed icons, then whatever lies outside the focused area; the text of
the focused area goes last (12-13: a terminal task needs every line of the terminal), its top (oldest) lines
first, and its text area (where typing goes) with it last of all (12-14, review: the newest output, the prompt and
the caret were the first left out). The view then ends with ``(+N more not shown)``; what is not shown keeps its
number and can still be clicked.

12-14 (review): what lies in no window, after a window's things, comes under an unnumbered ``outside any window:``,
else it read as the last window's.

M41 (12-14): a picture the seer (an icon namer on the G16, seer.py) has a hint for says it first among its notes,
``#3 icon ? x-mark (looks like "close", top right)``: what it looks like to another model, never her name for it
(``icon "close"``) nor her own guess (``icon "close"? x-mark``).
"""

from __future__ import annotations

import re

from .scene import HEADERS, MAX_TEXT, Element, Scene, drop_order, focus_area, typing_goes

BUDGET = 2400
MAX_LINE = 80
ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}
CELL = re.compile(r"r\d+c\d+")
PLACE = re.compile(r"x\d+ y\d+")
# a list cell shown as it reads: a number, a size, a time or a date (12-14, review: any short words passed, so a
# cell "TYPE yes" or "x, disabled" read as her own words or as the row's state)
PLAIN_CELL = re.compile(r"(?=.*\d)[\d .:/-]{1,12}(?:\s?(?:[kKMGT]i?B|B|%|[AP]M))?")
LOOSE = "outside any window:"
MAX_BEHIND = 150   # the line for what is behind a dialog: context, not things to act on


def _quote(text: str, room: int) -> str:
    text = text.replace('"', "'")
    if len(text) > room:
        text = text[:max(1, room - 3)] + "..."
    return f'"{text}"'


def _what(e: Element) -> str:
    """The words for a thing with no text: its name; else a guess with "?", or "?" alone, then how it is drawn
    (12-13, field test: "icon ? x-mark", "button icon ? triangle pointing right"), so a picture no word names yet
    can be guessed at on first sight. Her own word, once she has one, is said instead. 12-14 (field test,
    vocabulary): quoted (``icon "close"``, a guess ``icon "close"? x-mark``), since a word may have come from
    screen text (a label, a window's title): it is a name, never words to her."""
    if e.name:
        return _quote(e.name, 26)
    seen = f"{_quote(e.guess, 26)}?" if e.guess else "?"
    return f"{seen} {e.extra['look']}" if e.extra.get("look") else seen


def _ordinal(k: int) -> str:
    return ORDINALS.get(k, f"{k}th")


def _cell(text: str) -> str:
    """A list row's cell: as it reads when it is a number, a time, a date or a size (``13:15``, ``4.2 kB``), else
    quoted, since it is screen text going into her prompt."""
    return text if PLAIN_CELL.fullmatch(text) else _quote(text, 20)


def _body(e: Element, room: int) -> str:
    if e.kind == "icon":
        return f"icon {_what(e)}"
    if e.kind == "object":
        if e.name:
            return f"object {_quote(e.name, 26)}"
        if e.guess:   # 12-14 (live trial): a guess never hides how it is drawn
            drawn = e.extra.get("look") or e.text
            return f"object {_quote(e.guess, 26)}?" + (f" {drawn}" if drawn else "")
        return f"object {e.extra.get('look') or e.text or '?'}"
    if e.kind == "region":
        return f"region {e.text}"
    if e.kind in ("slider", "bar"):   # 12-13 (field test): a level as a share of the whole
        name = f" {_quote(e.text, room)}" if e.text else ""
        return f"{e.kind}{name} {e.extra.get('level', 0)}%"
    if e.kind == "scrollbar":
        return "scrollbar"
    if e.kind == "field" and e.extra.get("textarea"):
        return "text area"
    if e.kind == "button" and not e.text:
        return f"button icon {_what(e)}"
    if e.kind == "field" and e.extra.get("value") and e.text != e.extra.get("value"):
        return f"field {_quote(e.text, room // 2)} holding {_quote(e.extra['value'], room // 2)}"
    return f"{e.kind} {_quote(e.text, room)}"


def _where(e: Element) -> str:
    """Where a thing is, for the things whose words alone do not tell them apart, and anything on a board by its
    cell (12-13, review: a digit in a minesweeper's cell). 12-13 (field test): a tab's close or unsaved mark is said
    as that tab's."""
    if e.extra.get("tab"):
        return f"on tab {_quote(e.extra['tab'], 24)}"
    if e.kind == "object" and PLACE.fullmatch(e.at):   # 12-14: tenths of the map, and what it is next to
        return ", ".join([f"{e.at} of 10"] + ([e.extra["near"]] if e.extra.get("near") else []))
    if e.kind in ("icon", "object", "region") or (e.kind == "button" and not e.text) or CELL.fullmatch(e.at):
        return e.at
    return ""


# 12-13 (field test): states said in words where the bare word would puzzle
SAID = {"menu": "opens a menu", "open": "menu open"}
TYPING = "focused: typing goes here"   # a focused field's state (12-14, live trial)


def _notes(e: Element) -> list[str]:
    """A thing's notes before its place: list cells, a shortcut, its states; a scrollbar's place, a text area's
    caret."""
    notes = [SAID.get(s, s) for s in e.state]
    if typing_goes(e):   # 12-14 (live trial): where TYPE goes, said as plainly as a text area's caret is
        notes = [TYPING if s == "focused" else s for s in notes]
    if "open" in e.state:
        notes = [n for n in notes if n != SAID["menu"]]
    if e.extra.get("shortcut"):   # 12-13 (field test): kept, first: the prompt is keyboard-first
        notes.insert(0, e.extra["shortcut"])
    if e.extra.get("cells"):      # a list row's other cells (its time, its size)
        notes[:0] = [_cell(c) for c in e.extra["cells"]]
    if e.extra.get("where"):      # a scrollbar: where its thumb is
        notes.append(e.extra["where"])
    if e.extra.get("selected"):   # 12-14 (live trial): a text area's selected text, which typing replaces
        chosen = e.extra["selected"]
        said = "all selected" if chosen == "all" else f"selected {_quote(chosen, 40)}"
        notes.append(f"{said}: typing replaces it")
    elif e.extra.get("unseen"):   # its caret blinked off in this frame
        notes.append("caret not seen")
    if e.extra.get("typing") and not e.extra.get("selected"):     # a text area: where the caret is
        notes.append(f"typing goes here: {e.extra['typing']}")
    grid = e.extra.get("grid")
    if grid and "marks" in grid:  # 12-14: a map-like row of a monospaced region, and where its rarer glyphs stand
        a, b = grid["cols"]
        notes.append(f"row {grid['row']}, cols {a}-{b}" + "".join(
            f"; {_glyph(ch)} col {col}" for ch, col in grid["marks"]))
    if e.extra.get("seer") and not e.name:
        # M41: the seer's hint, first and in other words than her own guess (``"close"?``): not one of her words
        notes.insert(0, f"looks like {_quote(e.extra['seer'], 26)}")
    return notes


def _glyph(ch: str) -> str:
    """One glyph of a map as she reads it: as it is, unless it is a quote or a comma, which would muddle the line."""
    return {'"': "double quote", ",": "comma", ";": "semicolon"}.get(ch, ch)


def line(e: Element, nth: str = "") -> str:
    if e.kind == "window":
        # 12-13 (field test): the whole title (as M39's lines, up to 100): the prompt's own "Window title" line
        # is left out when this header says it
        return f"window {_quote(e.text, MAX_TEXT)}" + (" (focused)" if "focused" in e.state else "")
    elif e.kind == "menu":
        out = f"menu {_quote(e.text, 60)}"
    elif e.kind == "grid":
        cols, rows = e.text.split("x")
        out = f"grid {e.text} (cells r1c1 top-left to r{rows}c{cols})"
    else:
        notes = _notes(e)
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


def _numbered(scene: Scene) -> tuple[dict[int, str], set[int]]:
    """Each element's line, told apart from the lines that would read the same (``_apart``); and the ids of those
    that would (repeats are left out first when over the budget)."""
    things = scene.numbered()
    plain = {e.id: line(e) for e in things}
    same: dict[str, list[Element]] = {}
    for e in things:
        same.setdefault(plain[e.id].split(" ", 1)[1], []).append(e)
    out, repeats = dict(plain), set()
    for group in same.values():
        if len(group) > 1:
            for e, words in zip(group, _apart(group)):
                out[e.id] = line(e, words)
                repeats.add(e.id)
    return out, repeats


def _apart(group: list[Element]) -> list[str]:
    """Words that tell lines reading the same apart. One picture (one dHash) several times: "1st of 3", in
    reading order. Else by place: along their row ("leftmost", "middle", "2nd from left", "rightmost"), down their
    column, or by row and then along it ("upper row, leftmost"). 12-13 (field test)."""
    if all(e.dh and e.dh == group[0].dh for e in group):
        return [f"{_ordinal(k)} of {len(group)}" for k in range(1, len(group) + 1)]
    rows = _rows(group)
    if len(rows) == 1:
        return [_along(rows[0], e, "left", "right") for e in group]
    if all(_overlap(a.box[0], a.box[2], b.box[0], b.box[2]) for a in group for b in group):
        column = sorted(group, key=lambda e: e.box[1])
        return [_along(column, e, "top", "bottom") for e in group]
    out = []
    for e in group:
        k = next(i for i, r in enumerate(rows) if any(x is e for x in r))
        row = _row_word(k, len(rows))
        out.append(row if len(rows[k]) == 1 else f"{row}, {_along(rows[k], e, 'left', 'right')}")
    return out


def _overlap(a0, aw, b0, bw) -> bool:
    return min(a0 + aw, b0 + bw) > max(a0, b0)


def _rows(group: list[Element]) -> list[list[Element]]:
    rows: list[list[Element]] = []
    for e in sorted(group, key=lambda e: e.box[1]):
        row = next((r for r in rows if _overlap(r[0].box[1], r[0].box[3], e.box[1], e.box[3])), None)
        (row.append(e) if row is not None else rows.append([e]))
    return [sorted(r, key=lambda e: e.box[0]) for r in rows]


def _along(line_: list[Element], e: Element, first: str, last: str) -> str:
    ordered = sorted(line_, key=lambda x: x.box[0] if first == "left" else x.box[1])
    k, n = next(i for i, x in enumerate(ordered) if x is e) + 1, len(ordered)
    if k == 1:
        return f"{first}most" if first == "left" else "topmost"
    if k == n:
        return f"{last}most" if last == "right" else "lowest"
    if n == 3:
        return "middle"
    return f"{_ordinal(k)} from {first}"


def _row_word(k: int, n: int) -> str:
    if k == 0:
        return "upper row"
    if k == n - 1:
        return "lower row"
    return "middle row" if n == 3 else f"{_ordinal(k + 1)} row"


def _behind(scene: Scene, room: int = MAX_BEHIND) -> str:
    """12-13 (field test): one unnumbered line for what lies behind a dialog in front, so she knows where she is
    and that it waits for the dialog: its windows, and the labelled things that fit."""
    behind = [e for e in scene.elements if e.extra.get("behind")]
    if not behind:
        return ""
    windows = [e for e in behind if e.kind == "window"]
    things = [e for e in behind if e.kind not in HEADERS]
    head = "behind the dialog (answer it first): " + (", ".join(f"window {_quote(w.text, 40)}" for w in windows)
                                                       or "the rest of the screen")
    said, shown = [], 0
    # 12-13 (field test): a menu bar's openers say little of where she is: tabs, fields and buttons first
    for e in sorted(things, key=lambda e: "menu" in e.state):
        if e.kind not in ("tab", "item", "button", "field", "toggle") or not e.text:
            continue
        piece = f"{e.kind} {_quote(e.text, 24)}"
        if len(head) + sum(len(p) + 2 for p in said) + len(piece) + 20 > room:
            break
        said.append(piece)
        shown += 1
    rest = len(things) - shown
    out = head + (" with " + ", ".join(said) if said else "")
    return out + (f" and {rest} more" if rest and said else f" ({rest} things)" if rest else "")


def render(scene: Scene, budget: int = BUDGET) -> str:
    lines, repeats = _numbered(scene)
    headers = [line(e) for e in scene.elements if e.kind in HEADERS and not e.extra.get("behind")]
    behind = _behind(scene)
    things = scene.numbered()
    loose = any(e.extra.get("loose") for e in things)
    total = (sum(len(t) + 1 for t in headers) + sum(len(lines[e.id]) + 1 for e in things)
             + (len(behind) + 1 if behind else 0) + (len(LOOSE) + 1 if loose else 0))
    shown = {e.id for e in things}
    if total > budget:
        area = focus_area(scene.elements, scene.top, scene.w, scene.h)
        for e in drop_order(things, scene.top, area, repeats, lambda e: e.id):
            if total <= budget - 30:
                break
            shown.discard(e.id)
            total -= len(lines[e.id]) + 1
    out = []
    hidden = len(things) - len(shown) + scene.more
    outside = False
    for e in scene.elements:
        if e.extra.get("behind"):
            continue
        if e.kind in HEADERS:
            out.append(line(e))
        elif e.id in shown:
            if e.extra.get("loose") and not outside:
                out.append(LOOSE)
                outside = True
            out.append(lines[e.id])
    if behind:
        out.append(behind)
    if hidden:
        out.append(f"(+{hidden} more not shown)")
    return "\n".join(out)
