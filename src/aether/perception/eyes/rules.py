"""The rules that turn the helper's measurements into things on a screen (M40, 12-13).

Each rule is a small function over plain measurements (boxes in pixels, colours, OCR words), with nothing
specific to one toolkit or one game: a title bar is a short band with text across the top of an outlined area, a
menu is a column of rows at a regular pitch under the word that opened it, a disabled control is one whose label
is much fainter than its siblings'. The thresholds were set on the G16 workshop's GTK screens and four drawn
scenes (tests/fixtures); docs/m40.md lists them and where they fail.

A box is ``(x, y, w, h)``, origin top-left.
"""

from __future__ import annotations

import colorsys
import re
import statistics

Box = tuple[int, int, int, int]


# --------------------------------------------------------------------------- geometry and colour

def box(d: dict) -> Box:
    return (int(d["x"]), int(d["y"]), int(d["w"]), int(d["h"]))


def right(b: Box) -> int:
    return b[0] + b[2]


def bottom(b: Box) -> int:
    return b[1] + b[3]


def area(b: Box) -> int:
    return max(0, b[2]) * max(0, b[3])


def centre(b: Box) -> tuple[float, float]:
    return b[0] + b[2] / 2, b[1] + b[3] / 2


def holds(b: Box, point: tuple[float, float], tol: float = 0) -> bool:
    x, y = point
    return b[0] - tol <= x <= right(b) + tol and b[1] - tol <= y <= bottom(b) + tol


def inside(inner: Box, outer: Box, tol: int = 1) -> bool:
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
            and right(inner) <= right(outer) + tol and bottom(inner) <= bottom(outer) + tol)


def meet(a: Box, b: Box) -> int:
    w = min(right(a), right(b)) - max(a[0], b[0])
    h = min(bottom(a), bottom(b)) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0


def iou(a: Box, b: Box) -> float:
    m = meet(a, b)
    return m / (area(a) + area(b) - m) if m else 0.0


def join(boxes) -> Box:
    boxes = list(boxes)
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return (x0, y0, max(right(b) for b in boxes) - x0, max(bottom(b) for b in boxes) - y0)


def luma(rgb) -> float:
    r, g, b = rgb
    return 0.299 * r + 0.587 * g + 0.114 * b


def chroma(rgb) -> int:
    return max(rgb) - min(rgb)


def cdiff(a, b) -> int:
    return sum(abs(int(x) - int(y)) for x, y in zip(a, b))


def saturated(rgb) -> bool:
    _, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    return s > 0.4 and v > 0.25


COLOURS = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink")


def colour_word(rgb) -> str:
    """One of 12 plain colour names, by hue, saturation and value."""
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    if v < 0.22:
        return "black"
    if s < 0.18:
        return "white" if v > 0.85 else "grey"
    deg = h * 360
    if 15 <= deg < 45 and v < 0.6:
        return "brown"
    for limit, name in ((15, "red"), (40, "orange"), (68, "yellow"), (160, "green"), (195, "cyan"), (255, "blue"),
                        (295, "purple"), (345, "pink"), (361, "red")):
        if deg < limit:
            return name
    return "red"


def place(b: Box, frame: Box) -> str:
    """12-14 (field test): where a thing is on a map, in tenths of it, "x1 y1" the top left and "x10 y10" the bottom
    right: nine words could not tell two things in one corner apart, nor say which way one moved."""
    cx, cy = centre(b)
    col = min(10, max(1, int((cx - frame[0]) / max(1, frame[2]) * 10) + 1))
    row = min(10, max(1, int((cy - frame[1]) / max(1, frame[3]) * 10) + 1))
    return f"x{col} y{row}"


def gap(a: Box, b: Box) -> int:
    """How far apart two boxes are: 0 when they touch or overlap."""
    return max(0, max(a[0] - right(b), b[0] - right(a)), max(a[1] - bottom(b), b[1] - bottom(a)))


def side_of(a: Box, b: Box) -> str:
    """Where ``a`` is from ``b``: "left of", "right of", "above" or "below", by the larger offset of their centres."""
    (ax, ay), (bx, by) = centre(a), centre(b)
    if abs(ax - bx) >= abs(ay - by):
        return "left of" if ax < bx else "right of"
    return "above" if ay < by else "below"


def zone(b: Box, frame: Box) -> str:
    """Where a box is within a frame (a window, or the whole screen), in nine plain words."""
    cx, cy = centre(b)
    fx, fy = (cx - frame[0]) / max(1, frame[2]), (cy - frame[1]) / max(1, frame[3])
    row = "top" if fy < 1 / 3 else "bottom" if fy > 2 / 3 else ""
    col = "left" if fx < 1 / 3 else "right" if fx > 2 / 3 else ""
    return f"{row} {col}".strip() or "middle"


# --------------------------------------------------------------------------- words, glyphs, text groups

def line_height(words: list[dict]) -> float:
    longer = [w["box"][3] for w in words if len(w["t"]) > 1] or [w["box"][3] for w in words]
    return statistics.median(longer) if longer else 10.0


X_HEIGHT = set("acemnorsuvwxz")   # letters with no ascender and no descender
TYPED = set("$#%&*/\\<>=~^:;@")   # symbols a line of text holds (a prompt, a path): text, not pictures


def letter_height(words: list[dict], height: float) -> float:
    """12-14 (field test): how tall a digit or a capital stands on this line. A line whose longer words are all of
    x-height letters ("sun", "sea") is only as tall as a lower-case "x" (~0.7 of a digit), so its "3" and "6" were
    taken for icons taller than the text, and then for white objects on a list of colours."""
    longer = [w["t"] for w in words if len(w["t"]) > 1]
    if longer and all(set(t) <= X_HEIGHT for t in longer):
        return height / 0.7
    return height


def is_glyph(word: dict, edges: list[dict], height: float, alone: bool, tall: float = 0.0) -> dict | None:
    """12-13: OCR reads icons as one-character "words" (the sidebar's folder as "•", a sort arrow as "7", a
    checkbox as "O", a dropdown's arrow as "→"). Such a word is an icon, not text, when its box is an outline's
    that is taller than the line's text, colourful, or wider than a letter; or when it is a symbol on its own
    outline (or alone on its line). Returns the outline (or the word's own box) to stand for the icon."""
    if len(word["t"]) != 1:
        return None
    wb = word["box"]
    match = max(((iou(wb, box(e)), e) for e in edges if e["w"] >= 5 and e["h"] >= 5), default=(0, None),
                key=lambda pair: pair[0])
    e = match[1] if match[0] >= 0.5 else None
    # 12-13 (review): an edge's chroma is often its background's (white text on a blue title bar): a letter or
    # digit OCR is sure of is not made an icon by it ("Untitled 1 - Mousepad" lost its "1")
    letter = word["t"].isalnum() and word.get("c", 1) >= 0.5
    # 12-14 (field test): a letter or digit is measured against the line's letters (``tall``: ``letter_height``);
    # a typed symbol among words ("$" before "cat notes.txt") reaches above and below the letters, and was taken
    # for an icon, folded into the words after it as an item: the terminal's command line offered as a thing to
    # click, its prompt lost
    typed = word["t"] in TYPED and not alone and word.get("c", 1) >= 0.5
    limit = 1.6 * max(height, tall) if typed else 1.2 * (max(height, tall) if letter else height)
    if e is not None and (e["h"] > limit or (e["ch"] > 60 and not letter) or e["w"] > 1.3 * e["h"]):
        return e
    if not word["t"].isalnum():
        if e is not None and not e["text"] and e["w"] * e["h"] >= 30:
            return e
        if e is None and alone and wb[2] >= 5 and wb[3] >= 5:
            return {"x": wb[0], "y": wb[1], "w": wb[2], "h": wb[3], "ch": 0, "text": False}
    return None


def text_groups(words: list[dict], height: float, container) -> list[list[dict]]:
    """A line's words (left to right) as groups: a new group where the ink gap is wider than the text is tall
    (12-13: OCR's word boxes are padded ~5 px, so the gap is measured on boxes tightened to their ink), or where
    the next word sits in another box (one OCR line "Encoding: Default (UTF-8)" is a label and a dropdown)."""
    groups: list[list[dict]] = []
    for word in sorted(words, key=lambda w: w["box"][0]):
        if groups:
            last = groups[-1][-1]
            gap = word["box"][0] - right(last["box"])
            if gap <= height and container(word["box"]) is container(last["box"]):
                groups[-1].append(word)
                continue
        groups.append([word])
    return groups


# --------------------------------------------------------------------------- boxes: outlines and fills

def outlined(edges: list[dict], flats: list[dict]) -> list[dict]:
    """Boxes drawn as an outline around a fill (a button, a field, a checkbox): an edge component and the
    largest flat region inside it, inset at most 4 px on every side. The border is the outline's colour farthest
    from the fill."""
    out, used = [], set()
    for e in edges:
        eb = box(e)
        if eb[2] < 8 or eb[3] < 8:
            continue
        best = None
        for i, f in enumerate(flats):
            fb = box(f)
            if (0 <= fb[0] - eb[0] <= 4 and 0 <= right(eb) - right(fb) <= 4 and 0 <= fb[1] - eb[1] <= 4
                    and 0 <= bottom(eb) - bottom(fb) <= 4 and area(fb) * 2 >= area(eb)):
                if best is None or f["area"] > flats[best]["area"]:
                    best = i
        if best is None:
            continue
        f = flats[best]
        border = max((e["lo"], e["hi"], e["cc"]), key=lambda c: cdiff(c, f["fill"]))
        out.append({"box": eb, "fill": f["fill"], "border": border, "framed": True, "fr": f["fr"], "flat": f,
                    "edge": e, "inset": box(f)[1] - eb[1]})
        used.add(best)
    for i, f in enumerate(flats):
        if i in used:
            continue
        bordered = f["border"] is not None and 1 <= f["bw"] <= 2
        out.append({"box": box(f), "fill": f["fill"], "border": f["border"] if bordered else None,
                    "framed": bordered, "fr": f["fr"], "flat": f, "edge": None, "inset": 0})
    return out


def parents(boxes: list[dict]) -> None:
    """Each box's parent: the smallest larger box holding it (sorted by area, so the first that holds it)."""
    order = sorted(range(len(boxes)), key=lambda i: area(boxes[i]["box"]))
    for pos, i in enumerate(order):
        boxes[i]["parent"] = None
        for j in order[pos + 1:]:
            if area(boxes[j]["box"]) > area(boxes[i]["box"]) and inside(boxes[i]["box"], boxes[j]["box"]):
                boxes[i]["parent"] = j
                break


def parent_fill(boxes: list[dict], i: int):
    j = boxes[i].get("parent")
    while j is not None:
        if boxes[j].get("fill") is not None:
            return boxes[j]["fill"]
        j = boxes[j].get("parent")
    return None


# --------------------------------------------------------------------------- windows

def title_bars(flats: list[dict], groups: list[dict], outlines: list[Box]) -> list[dict]:
    """A window: a band 14-34 px tall with text in it, across the top of an outlined area of the same width
    (the window's frame). Returns {box, bar, title, groups}."""
    found = []
    for f in flats:
        fb = box(f)
        if not (14 <= fb[3] <= 34 and fb[2] >= 100):
            continue
        texts = [g for g in groups if holds(fb, centre(g["box"]))]
        if not texts:
            continue
        # 12-14 (live trial): a title is one row of text; two lines of selected text at the top of a text view are no
        # bar (`new window "lamber amber"`)
        tall = max(g["box"][3] for g in texts)
        if max(centre(g["box"])[1] for g in texts) - min(centre(g["box"])[1] for g in texts) > 0.5 * tall:
            continue
        # 12-13: the frame holds the bar (starts at most 6 px above it); a menubar or a menu's row has its
        # body below it, not around it
        body = [b for b in outlines if abs(b[0] - fb[0]) <= 4 and abs(right(b) - right(fb)) <= 4
                and fb[1] - 6 <= b[1] <= fb[1] and b[3] >= fb[3] + 20]
        if body:
            whole = join([fb, max(body, key=area)])
        else:
            # 12-14 (field test): a window partly under another that reaches past its side has no frame of its own
            # width: its outline runs on into the other's. The bar spans the window, so the window is the bar's
            # width down that outline (was: no window, and its title and close mark lay "outside any window", and a
            # change report said "new window" when it came out from under)
            wide = [b for b in outlines if abs(b[0] - fb[0]) <= 4 and right(b) > right(fb) + 4
                    and fb[1] - 6 <= b[1] <= fb[1] and b[3] >= fb[3] + 20]
            if not wide:
                continue
            under = max(wide, key=area)
            whole = (min(fb[0], under[0]), under[1], right(fb) - min(fb[0], under[0]), bottom(under) - under[1])
        if any(abs(w["box"][1] - whole[1]) <= 4 and abs(w["box"][0] - whole[0]) <= 4 for w in found):
            continue
        title = " ".join(g["text"] for g in sorted(texts, key=lambda g: g["box"][0]))
        found.append({"box": whole, "bar": fb, "title": title, "groups": texts})
    return found


# --------------------------------------------------------------------------- menus and lists

def stacks(groups: list[dict]) -> list[list[dict]]:
    """Columns of rows: groups whose left edges line up (within 4 px), at a regular pitch (within 20% of the
    median), at least three, with the pitch at least 1.7x the text height. 12-13: text areas and terminals have
    lines 1.3x their height apart; menus and lists 2-2.5x."""
    columns: list[list[dict]] = []
    for g in sorted(groups, key=lambda g: g["box"][0]):
        for col in columns:
            if abs(col[0]["box"][0] - g["box"][0]) <= 4:
                col.append(g)
                break
        else:
            columns.append([g])
    runs = []
    for col in columns:
        col.sort(key=lambda g: centre(g["box"])[1])
        run: list[dict] = []
        for g in col:
            if run:
                pitch = centre(g["box"])[1] - centre(run[-1]["box"])[1]
                usual = statistics.median([centre(b["box"])[1] - centre(a["box"])[1] for a, b in zip(run, run[1:])]
                                          or [pitch])
                if pitch < 4 or abs(pitch - usual) > 0.2 * usual:
                    runs.append(run)
                    run = []
            run.append(g)
        runs.append(run)
    out = []
    for run in runs:
        if len(run) < 3:
            continue
        pitch = statistics.median([centre(b["box"])[1] - centre(a["box"])[1] for a, b in zip(run, run[1:])])
        height = statistics.median([g["h"] for g in run])
        if pitch >= 1.7 * height:
            out.append(run)
    return out


def panel_of(run: list[dict], boxes: list[dict], pitch: float, width: int = 1024) -> Box:
    """The panel a column of rows is drawn on (``drawn_panel``), else the rows themselves padded by half a pitch."""
    drawn = drawn_panel(run, boxes, width)
    if drawn is not None:
        return drawn
    rows = join(g["box"] for g in run)
    return (rows[0] - 4, int(rows[1] - pitch / 2), rows[2] + 8, int(rows[3] + pitch))


def drawn_panel(run: list[dict], boxes: list[dict], width: int = 1024) -> Box | None:
    """The boxes holding a column's rows that share one left edge and width (a menu's sections), joined: the panel
    it is drawn on, as a drop-down menu is; None when the rows lie on no such box (a list's rows, in a list wider
    than a menu)."""
    holders = []
    for g in run:
        gb = g["box"]
        best = None
        for b in boxes:
            bb = b["box"]
            if (inside(gb, bb, 0) and gb[2] + 20 <= bb[2] <= 0.6 * width and bb[3] < 600
                    and (best is None or area(bb) < area(best))):
                best = bb
        if best is not None:
            holders.append(best)
    if holders:
        key = statistics.mode([(h[0] // 4, h[2] // 4) for h in holders])
        same = [h for h in holders if (h[0] // 4, h[2] // 4) == key]
        if len(same) * 2 >= len(run):
            return join(same)
    return None


def opener(panel: Box, groups: list[dict], run: list[dict]) -> dict | None:
    """The word that opened a drop-down menu: just above the panel (within 12 px), over its left part."""
    for g in groups:
        if g in run:
            continue
        gb = g["box"]
        if 0 <= panel[1] - bottom(gb) <= 12 and panel[0] - 4 <= centre(gb)[0] <= panel[0] + 0.6 * panel[2]:
            return g
    return None


# 12-13 (field test): the modifier names every desktop writes beside a menu item, by the first letters OCR keeps
# of them (it reads "Ctrl" as "Ctri", "CtrI", "Ctr|")
MODIFIERS = (("ctr", "Ctrl"), ("shi", "Shift"), ("alt", "Alt"), ("sup", "Super"), ("met", "Meta"), ("cmd", "Cmd"),
             ("opt", "Option"))
NAMED_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,9}|F\d{1,2}|\d")
SYMBOL_KEY = re.compile(r"[^\sA-Za-z0-9\"'()\[\]{}<>`\\]")


def shortcut(text: str) -> str | None:
    """A menu item's key combination as it is typed ("Ctrl+S", "Shift+Ctrl+W", "Delete"), or None when the words
    are not one. 12-13 (field test): the prompt is keyboard-first, so an item's shortcut is worth its few
    characters; OCR's spaces and stray bars are taken out ("Ctri +P", "CtrI+Y|"), and since it is screen text
    going into her prompt, only a key's shape passes (a modifier name, then a key name of <= 10 letters or one
    symbol): nothing else on the screen can ride along."""
    flat = "".join(text.split())
    if flat.endswith("++"):   # Ctrl++ : the key is the plus
        parts, key = flat[:-2].split("+"), "+"
    else:
        *parts, key = flat.split("+")
        key = key.strip("|") or key
    mods = []
    for part in parts:
        name = next((full for start, full in MODIFIERS if part.casefold().startswith(start)), None)
        if name is None or len(part) > 8:
            return None
        mods.append(name)
    if NAMED_KEY.fullmatch(key):
        key = key.upper() if len(key) == 1 else key
    elif not SYMBOL_KEY.fullmatch(key):
        return None
    if not mods and (len(key) < 2 or not key[0].isupper()):
        return None   # a lone key is a named one ("Delete", "F5"), not a stray letter or word in lower case
    return "+".join(mods + [key])


# --------------------------------------------------------------------------- toggles

def toggle_state(b: dict, boxes: list[dict], edges: list[dict] = ()) -> str | None:
    """Is a small square or round box a checkbox or radio, and is it on? None when it is neither.

    - a hollow square: a border of 1-2 px around a plain fill, light or (12-13, review: a dark theme) unlike its
      border -> off; with a tick or dot of contrasting ink inside it (black on white, light on dark) -> on;
    - a square filled with a strong colour, with something (a tick) cut out of it -> on;
    - a ring's inside (a plain disc, filling about pi/4 of its box) -> off; with a dot in it (the inside then
      fills under 60% of its box, and a smaller box sits in it) -> on.
    12-13: a folder icon (16x12, two blues) is none of these; a toggle also needs its label to its right."""
    fb, f = b["box"], b["flat"]
    if f is None or not (9 <= fb[2] <= 22 and 9 <= fb[3] <= 22 and abs(fb[2] - fb[3]) <= 2):
        return None
    fill, fr = b["fill"], f["fr"]
    hollow = (b["framed"] and b["border"] is not None and chroma(fill) <= 30
              and (luma(fill) > 180 or cdiff(b["border"], fill) >= 60))
    if hollow and _ink_mark(fb, fill, edges):
        return "on"
    if hollow and fr >= 0.85:
        return "off"
    inner = box(f)
    whole = all(abs(a - b) <= 2 for a, b in zip(inner, fb))   # a checkbox's fill covers its square
    if chroma(fill) > 80 and 0.5 <= fr < 0.9 and whole:
        return "on"
    if b["edge"] is None:
        return None
    if 0.6 <= fr <= 0.86 and chroma(fill) <= 30:
        return "off"
    cx, cy = centre(fb)
    dots = [x for x in boxes if x is not b and inside(x["box"], fb, 0) and area(x["box"]) * 2 < area(fb)
            and abs(x["box"][2] - x["box"][3]) <= 2 and abs(centre(x["box"])[0] - cx) <= 2
            and abs(centre(x["box"])[1] - cy) <= 2]
    if fr < 0.6 and dots:   # a dot in the middle of a ring
        return "on"
    return None


def _ink_mark(fb: Box, fill, edges: list[dict]) -> bool:
    """A tick or a dot inside a plain square: an outline within it, at least a third of its side, whose ink differs
    from the fill by more than 60 in luma (12-13, review: a black tick on white, a light one on dark)."""
    for e in edges:
        eb = box(e)
        if eb == fb or not inside(eb, fb, 0) or max(eb[2], eb[3]) < fb[2] / 3 or area(eb) * 10 >= area(fb) * 9:
            continue
        if max(abs(luma(c) - luma(fill)) for c in (e["lo"], e["hi"])) > 60:
            return True
    return False


def ticked_square(e: dict, flats: list[dict]):
    """12-13 (review): a checkbox ticked in ink unlike its plain fill, the tick touching the border: the outline is
    one piece with the tick, and the tick cuts the inside into fills that cover 40-85% of it. Returns the fill, or
    None. (A hollow square's inside is one fill, whole: the outlined box and ``toggle_state`` see it.)"""
    eb = box(e)
    if e["text"] or not (9 <= eb[2] <= 22 and 9 <= eb[3] <= 22 and abs(eb[2] - eb[3]) <= 2):
        return None
    inner = [f for f in flats if inside(box(f), eb, 0) and box(f) != eb]
    if not inner or any(chroma(f["fill"]) > 30 for f in inner):
        return None
    fill = max(inner, key=lambda f: f["area"])["fill"]
    if any(cdiff(f["fill"], fill) > 30 for f in inner):
        return None
    side = (eb[2] - 2) * (eb[3] - 2)   # inside a 1 px border
    if not 0.4 * side <= sum(f["area"] for f in inner) < 0.85 * side:
        return None
    return fill if max(abs(luma(c) - luma(fill)) for c in (e["lo"], e["hi"])) > 60 else None


# --------------------------------------------------------------------------- shapes

def shape(flat: dict) -> str:
    """A filled region's shape from how much of its box it fills and its row and column profiles."""
    fr, rows, cols = flat["fr"], flat.get("pr") or [1, 1, 1], flat.get("pc") or [1, 1, 1]
    w, h = flat["w"], flat["h"]

    def rising(p):
        return abs(p[0] - 0.25) <= 0.17 and abs(p[1] - 0.5) <= 0.15 and abs(p[2] - 0.75) <= 0.17

    if fr >= 0.9:
        return "square" if 0.8 <= w / max(1, h) <= 1.25 else "bar"
    if 0.35 <= fr <= 0.65 and (rising(rows) or rising(rows[::-1]) or rising(cols) or rising(cols[::-1])):
        return "triangle"
    if 0.68 <= fr <= 0.86 and min(rows[1], cols[1]) >= 0.9 and min(rows[0], rows[2], cols[0], cols[2]) >= 0.6:
        return "disc"
    return "blob"


def heading(measure: dict) -> str | None:
    """12-14 (field test): which way a pointed shape points, from its width at 25, 50 and 75% of its height (and
    its height across): a shape that widens steadily downwards points up; one that narrows to the right points
    right. None when it widens both ways (a diagonal) or neither."""
    rows, cols = measure.get("pr") or [1, 1, 1], measure.get("pc") or [1, 1, 1]

    def trend(p) -> int:
        if p[0] + 0.3 <= p[2] and p[0] <= p[1] + 0.05 and p[1] <= p[2] + 0.05:
            return 1
        if p[2] + 0.3 <= p[0] and p[2] <= p[1] + 0.05 and p[1] <= p[0] + 0.05:
            return -1
        return 0

    down, across = trend(rows), trend(cols)
    if down and across:
        return None
    return {1: "up", -1: "down"}.get(down) or {1: "left", -1: "right"}.get(across)


def halves(b: Box, measure: dict) -> list[tuple[Box, dict]] | None:
    """12-14 (field test): two things touching side by side, as one outline with a waist (its middle much thinner
    than the middles of its two halves): the two halves, each measured as the whole (its fill; across it, the
    fuller of the two halves' middles, and the whole's sides), or None."""
    rows, cols = measure.get("pr") or [1, 1, 1], measure.get("pc") or [1, 1, 1]
    x, y, w, h = b
    if min(cols[0], cols[2]) >= 0.6 and cols[1] <= 0.5 * min(cols[0], cols[2]) and w >= 1.4 * h:
        across = {**measure, "pc": [rows[0], max(cols[0], cols[2]), rows[2]]}
        return [((x, y, w // 2, h), {**across, "w": w // 2}), ((x + w // 2, y, w - w // 2, h), {**across, "w": w - w // 2})]
    if min(rows[0], rows[2]) >= 0.6 and rows[1] <= 0.5 * min(rows[0], rows[2]) and h >= 1.4 * w:
        down = {**measure, "pr": [cols[0], max(rows[0], rows[2]), cols[2]]}
        return [((x, y, w, h // 2), {**down, "h": h // 2}), ((x, y + h // 2, w, h - h // 2), {**down, "h": h - h // 2})]
    return None
