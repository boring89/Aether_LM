"""The order she reads a screen in (M40, 12-13, field test).

Numbers are reading order, and the 9B reads the list top to bottom, so the order has to be a person's: one row
at a time, left to right, and one part of a window before the next. Before, things were sorted by fixed 12 px
bands: a calendar's row of digits drawn at y=119 and y=120 split in two ("9 10 12 13 8 11 14"), and a sidebar's
places mixed with the file list beside them.

- **Rows by overlap**: two things are on one row when their text (or, for a tall thing, its top 32 px) overlaps
  the row's first thing by half the smaller height. The row's first thing anchors it, so a column of rows can
  never chain into one.
- **Panes**: a long vertical line inside a window (>= 100 px; a sidebar's edge, a divider between two panes) cuts
  it; what lies between two such lines is read whole before what lies beside it. More than three such lines in one
  window are a table's or a board's lines, not panes: those are read by rows.
- **A board** is read by its cells, row by row.

Nothing here knows an app: lines, boxes and overlaps only.
"""

from __future__ import annotations

from .rules import Box, bottom, centre, holds, right

ROW_CAP = 32        # a tall thing's row is the row of its top
DIVIDER = 100       # a vertical line at least this long inside a window is a pane's edge
MAX_DIVIDERS = 3    # more in one window: a table's or a board's lines, read by rows
MERGE = 4           # lines this close are one edge (a 2 px divider is drawn as two)


def spot(e) -> tuple[float, float]:
    """The point that says which pane, menu or window a thing is read with: its centre; a text area's caret (12-13,
    field test: the area under an open menu is read with its window, at its caret's line)."""
    caret = e.extra.get("caret")
    return centre(caret if isinstance(caret, tuple) else e.box)


def band(e) -> tuple[float, float]:
    """The vertical span that places a thing in a row: its label's (a menu item's row is taller than its words),
    else its box's top part."""
    label = e.extra.get("label")
    b = label if isinstance(label, tuple) else e.box
    return float(b[1]), float(b[1] + max(1, min(b[3], ROW_CAP)))


def rows(units: list[tuple]) -> list[list[tuple]]:
    """``units``: (band, x, payload). Grouped into rows by overlap with each row's first unit, each row left to
    right."""
    out: list[list[tuple]] = []
    for u in sorted(units, key=lambda u: (u[0][0], u[1])):
        if out:
            a = out[-1][0][0]
            overlap = min(a[1], u[0][1]) - max(a[0], u[0][0])
            if overlap > 0 and overlap >= 0.5 * min(a[1] - a[0], u[0][1] - u[0][0]):
                out[-1].append(u)
                continue
        out.append([u])
    return [sorted(r, key=lambda u: u[1]) for r in out]


def dividers(holder: Box, rules: list[dict], away: list[Box] = ()) -> list[tuple[float, float, float]]:
    """The pane edges inside ``holder``: (x, top, bottom) of each long vertical line well inside it (not its own
    frame), not in ``away`` (a board, or the windows when the holder is the screen), lines <= 4 px apart joined."""
    lines = []
    for r in rules:
        if r.get("o") != "v" or r["len"] < DIVIDER:
            continue
        x, y0, y1 = r["x"], r["y"], r["y"] + r["len"]
        if not (holder[0] + 8 < x < right(holder) - 8 and holder[1] - 2 <= y0 and y1 <= bottom(holder) + 2):
            continue
        if any(holds(a, (x, (y0 + y1) / 2)) for a in away):
            continue
        lines.append([x, y0, y1])
    merged: list[list[float]] = []
    for x, y0, y1 in sorted(lines):
        last = merged[-1] if merged else None
        if last is not None and x - last[0] <= MERGE and y0 <= last[2] and last[1] <= y1:
            last[1], last[2] = min(last[1], y0), max(last[2], y1)
        else:
            merged.append([x, y0, y1])
    return [] if len(merged) > MAX_DIVIDERS else [tuple(m) for m in merged]


def pane_of(point, edges: list[tuple]) -> tuple | None:
    """(left edge x or None, right edge x or None, top) of the pane holding ``point``, or None outside every one."""
    x, y = point
    covering = [d for d in edges if d[1] <= y <= d[2]]
    left = max((d for d in covering if d[0] < x), default=None, key=lambda d: d[0])
    right_ = min((d for d in covering if d[0] >= x), default=None, key=lambda d: d[0])
    if left is None and right_ is None:
        return None
    top = min(d[1] for d in (left, right_) if d is not None)
    return (left[0] if left else None, right_[0] if right_ else None, top)


def reading_order(things: list, holder: Box, rules: list[dict], grid=None, away: list[Box] = ()) -> list:
    """``things`` (elements) in a person's reading order within ``holder``: panes and a board each read whole,
    in rows by overlap."""
    gbox = grid.box if grid is not None else None
    edges = dividers(holder, rules, list(away) + ([gbox] if gbox else []))
    units: list[tuple] = []
    panes: dict = {}
    for e in things:
        c = spot(e)
        key = "grid" if gbox is not None and holds(gbox, c) else pane_of(c, edges)
        if key is None:
            units.append((band(e), e.box[0], [e]))
        else:
            panes.setdefault(key, []).append(e)
    for key, members in panes.items():
        if key == "grid":
            cell = lambda e: (int((centre(e.box)[1] - grid.y) // grid.pitch_y),  # noqa: E731
                              int((centre(e.box)[0] - grid.x) // grid.pitch_x))
            inner = sorted(members, key=cell)
            top, x = gbox[1], gbox[0]
        else:
            inner = [u[2][0] for row in rows([(band(e), e.box[0], [e]) for e in members]) for u in row]
            top, x = key[2], key[0] if key[0] is not None else holder[0]
        units.append(((float(top), float(top + ROW_CAP)), x, inner))
    return [e for row in rows(units) for u in row for e in u[2]]


def holder_of(e, boxes: list[Box]) -> Box | None:
    """The smallest of ``boxes`` that holds the thing's centre (a window, a menu's panel)."""
    c = centre(e.box)
    return min((b for b in boxes if holds(b, c)), key=lambda b: b[2] * b[3], default=None)
