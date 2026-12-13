"""A screen as numbered things (M40, 12-13): the interpreting half of the eyes.

``build_scene`` turns one parse of the helper (eyes.swift) into a ``Scene``: windows, menus and their items,
buttons, fields, toggles, tabs, icons, text, and where there is a board or a map (the whole frame when no window
is on it; else a grid, or a window's client area of colourful fills: 12-13, review, games run inside the window
manager's frames) a grid, regions and objects. Each thing gets a kind from a closed set, its text, states that
are measured (disabled, on, focused...) rather than guessed, and a click point the model never sees: she acts by
number, the host clicks the point.

Nothing here is written for one toolkit. The rules (rules.py) are about boxes, fills, outlines, pitches and
contrasts; the thresholds came from the G16 workshop's GTK screens and four drawn scenes, and docs/m40.md says
where they fail.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from . import mono
from . import rules as R
from .grid import Grid, cell_fill, find_grid
from .look import look
from .order import band, reading_order, spot
from .order import rows as order_rows
from .rules import Box, box, centre, holds, inside, join, right
from .vocab import alike, rank_spots, shape_of, spot_of

# 12-13 (field test): slider, bar (a level: progress, health) and scrollbar; the states menu (a menu bar's opener)
# and open (the opener of the menu open now)
KINDS = ("window", "menu", "item", "button", "field", "toggle", "tab", "icon", "text", "grid", "object", "region",
         "slider", "bar", "scrollbar")
STATES = ("disabled", "on", "off", "focused", "selected", "empty", "submenu", "dropdown", "menu", "open")
HEADERS = ("window", "menu", "grid")   # shown, but not numbered: nothing to click
MAX_ELEMENTS = 60
MAX_TEXT = 100   # 12-13 (review): as M39's lines (vm/desktop.MAX_LINE), so a terminal's line is not cut shorter
MAX_CELLS = 3    # a list row's other cells said with its item (12-13, field test)
CONTENT = re.compile(r"[0-9./\\@:~_]")   # 12-14: a file's or a datum's name, not an interface word
WIDE_ROW = 0.5   # 12-14: a row across half its window or more is the window's content (a sidebar is narrow)
STROKES = "lI|1!"   # the letters OCR makes of a caret (12-13, field test)
AMBIGUOUS_KEYS = ("1", "I", "L", "|", "0", "O")   # a shortcut's keys OCR swaps (12-14, review)
THIN_KEYS = ("1", "I", "L", "|")
COLOURFUL = "colourful picture"   # 12-14 (field test): the look-word of a picture in several colours
SAME_TITLE = 0.8   # 12-14 (live trial): a title bar's OCR this like the capture's focus is that window's title
TEXT_VIEW = 0.6    # 12-14 (review): a text view with no caret seen fills this share of its window (an editor's 88%)


@dataclass
class Element:
    kind: str
    text: str = ""
    state: tuple = ()
    box: Box = (0, 0, 0, 0)       # pixels: host only, never rendered
    click: tuple = (0, 0)         # pixels: host only
    id: int = 0                   # 1..N in reading order; 0 for headers
    name: str = ""                # what her vocabulary calls it (sure)
    guess: str = ""               # a near match or a tentative name
    parent: int = 0               # the header (window, menu, grid) it is in, by index in Scene.elements
    at: str = ""                  # a zone in its window, or a cell
    dh: str = ""                  # its picture's dHash (icons, text-less buttons, objects)
    fp: str | None = None         # its picture's feature print (float16, base64)
    ink: float = 0.0              # the label's contrast (for sibling-relative states)
    extra: dict = field(default_factory=dict)

    def label(self) -> str:
        """How it is called in words: its text, else its name, else what it looks like, else its kind."""
        return self.text or self.name or self.guess or self.extra.get("look", "") or self.kind

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "text": self.text, "state": list(self.state), "name": self.name,
                "guess": self.guess, "at": self.at, "box": list(self.box), "click": list(self.click), "dh": self.dh}


@dataclass
class Scene:
    id: int
    focus: str
    w: int
    h: int
    elements: list[Element]
    lines: list[tuple]                    # M39's reader tuples (text, left, centre y, width), as read_pixels
    words: list[tuple] = field(default_factory=list)   # (text, box) of every OCR word, for text clicks
    grid: Grid | None = None
    top: Box | None = None                # the topmost panel: an open menu or a dialog
    cut: bool = False
    frame: object = None
    ms: dict = field(default_factory=dict)
    more: int = 0                         # things past MAX_ELEMENTS, not numbered
    diff: dict | None = None              # the helper's difference from the frame before (parse --prev)

    def numbered(self) -> list[Element]:
        return [e for e in self.elements if e.id > 0]

    def find(self, number: int) -> Element | None:
        return next((e for e in self.elements if e.id == number), None)

    def as_dict(self) -> dict:
        """A stable JSON form: the hook for reflexes she may write herself later."""
        return {"id": self.id, "focus": self.focus, "size": [self.w, self.h], "cut": self.cut,
                "grid": self.grid.as_dict() if self.grid else None, "top": list(self.top) if self.top else None,
                "elements": [e.as_dict() for e in self.elements]}


def reader_lines(raw: dict) -> list[tuple]:
    """The OCR lines exactly as M39's reader gives them (hal.components.read_pixels): confidence >= 0.3,
    (text, left, centre y, width) in pixels, sorted by (y rounded to 2 places, x) as fractions."""
    w, h = raw["w"], raw["h"]
    kept = [l for l in raw["lines"] if l["c"] >= 0.3]
    kept.sort(key=lambda l: (round(l["f"][1], 2), l["f"][0]))
    return [(l["t"], round(l["f"][0] * w), round((l["f"][1] + l["f"][3] / 2) * h), round(l["f"][2] * w))
            for l in kept]


def _long(b: Box) -> bool:
    """A box long and thin enough to be a bar, a slider's track or a scrollbar (``find_meters``): the cheap test
    first, since a board has hundreds of outlines."""
    return min(b[2], b[3]) >= 3 and max(b[2], b[3]) >= 40 and max(b[2], b[3]) >= 5 * min(b[2], b[3])


def _said(text: str, room: int = 30) -> str:
    """Screen text inside a note: quoted, its own quotes made single, cut to ``room``."""
    text = text.replace('"', "'")
    return '"' + (text if len(text) <= room else text[:room - 3] + "...") + '"'


def clean(text: str) -> str:
    """Spaces made one; past MAX_TEXT cut, with "..." so the cut shows."""
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 3].rstrip() + "..."


def focus_area(elements: list[Element], top: Box | None, w: int, h: int) -> Box:
    """Where she is working: the topmost panel (an open menu, a dialog), else the focused window, else the only
    window, else the whole frame."""
    if top is not None:
        return top
    focused = [e for e in elements if e.kind == "window" and "focused" in e.state]
    if focused:
        return focused[0].box
    windows = [e for e in elements if e.kind == "window"]
    return windows[-1].box if len(windows) == 1 else (0, 0, w, h)


def typing_goes(e: Element) -> bool:
    """12-14 (live trial): a focused field (not a text area, which says its caret's place): where TYPE goes. In the
    trial a dialog's name field read only "(focused, empty)", and she clicked the path bar, folders and a sidebar
    place, and typed the name into a search box that took the focus."""
    return e.kind == "field" and "focused" in e.state and not e.extra.get("textarea")


def drop_rank(e: Element, top: Box | None, area: Box, repeat: bool = False) -> int:
    """Lower is left out first (render's budget, and MAX_ELEMENTS): regions, unnamed icons (repeated ones outside
    the topmost panel first), text outside the focused area, the rest outside it, the focused area's other things,
    its text, and last of all its text area (where typing goes)."""
    in_top = top is not None and holds(top, centre(e.box))
    unnamed = e.kind == "icon" and not e.name
    if e.kind == "region":
        return 0
    if unnamed and repeat and not in_top:
        return 1
    if unnamed:
        return 2
    if not holds(area, centre(e.box)):
        return 3 if e.kind == "text" else 4
    # 12-14 (review): where typing goes outlasts the text it holds; 12-14 (live trial): so does a focused field
    if e.extra.get("textarea") or typing_goes(e):
        return 7
    return 5 if e.kind != "text" else 6


def drop_order(things: list[Element], top: Box | None, area: Box, repeats=frozenset(), pos=None) -> list[Element]:
    """Who is left out first: by rank (``drop_rank``); within the focused area's text, the top (oldest) line first,
    as a terminal scrolls, so its newest output and its prompt stay; else the last in reading order first. ``pos``:
    a thing's place in reading order (its number, once it has one)."""
    pos = pos or (lambda e: e.id)

    def key(e: Element):
        rank = drop_rank(e, top, area, e.id in repeats)
        return rank, pos(e) if rank == 6 else -pos(e)
    return sorted(things, key=key)


# --------------------------------------------------------------------------- the builder

class _Builder:
    """One parse to one scene. Things found are marked used, so each mark on the screen is one element."""

    def __init__(self, raw: dict, focus: str, vocab=None):
        self.raw, self.focus, self.vocab = raw, focus, vocab
        self.W, self.H = raw["w"], raw["h"]
        self.screen = (0, 0, self.W, self.H)
        self.edges = raw.get("edges") or []
        self.flats = raw.get("flats") or []
        self.cands = raw.get("cands") or []
        self.boxes = R.outlined(self.edges, self.flats)
        R.parents(self.boxes)
        self.rects = [box(r) for r in raw.get("rects") or []]
        self.elements: list[Element] = []
        self.used: set[int] = set()     # id() of groups, boxes, blobs consumed
        self.windows: list[dict] = []
        self.panels: list[Box] = []     # open menus
        self.menus: list[Element] = []  # their headers, in the order they were found (the topmost last)
        self.openers: list[Box] = []    # the words that opened them (12-13, field test: marked in the menu bar)
        self.marks: dict[int, Element] = {}   # a tab's close or unsaved mark (id of its pool item) -> the tab
        self.grid: Grid | None = None
        self.areas: list[Box] = []      # where the scene pass runs (scene_areas)
        self.selections: list[dict] = []   # selected text's highlights (find_selections; 12-14, live trial)

    # --- reading ---

    def read(self) -> None:
        self.words: list[tuple] = []
        self.glyphs: list[dict] = []
        self.groups: list[dict] = []
        holders = sorted(self.boxes, key=lambda b: R.area(b["box"]))

        def container(wb):
            point = centre(wb)
            return next((b for b in holders if holds(b["box"], point) and b["box"][3] >= wb[3] + 2
                         and b["box"][2] >= wb[2] + 2), None)

        self.carets = self.find_carets()
        for index, line in enumerate(l for l in self.raw["lines"] if l["c"] >= 0.3):
            cells = line.get("grid")   # 12-14: a row of a monospaced region, read from its cells (mono.py)
            words = [{"t": w["t"] if cells else self.uncaret(w["t"], box(w)), "box": box(w), "ink": w.get("ink", 0),
                      "line": index, "c": line["c"]} for w in line["words"]]
            words = [w for w in words if w["t"]]
            self.words += [(w["t"], w["box"]) for w in words]
            if cells:   # each cell is a character read as one: no glyph-words, and a row is one thing
                parts = [words] if words else []
                height = R.line_height(words) if words else 10.0
            else:
                words = [w for w in words if not self.button_row(w)]
                height = R.line_height(words)
                tall = R.letter_height(words, height)
                keep = []
                for w in words:
                    g = R.is_glyph(w, self.edges, height, alone=len(words) == 1, tall=tall)
                    if g is not None:
                        self.glyphs.append({"x": g["x"], "y": g["y"], "w": g["w"], "h": g["h"], "ch": g.get("ch", 0),
                                            "text": False, "glyph": w["t"]})
                    else:
                        keep.append(w)
                parts = R.text_groups(keep, height, container)
            for part in parts:
                self.groups.append({"text": clean(" ".join(w["t"] for w in part)), "box": join(w["box"] for w in part),
                                    "words": part, "ink": statistics.median(w["ink"] for w in part),
                                    "h": statistics.median(w["box"][3] for w in part), "line": index,
                                    "grid": cells})
        # the icon pool: compact non-text outlines, glyph-words, small bordered fills (a window's buttons whose
        # outline joined the frame's)
        # 12-13 (review): a lone digit is text too ("Lives: 3", a calendar's days); a lone letter is not, since OCR
        # reads close and window buttons as "x" or "o"
        word_boxes = [w["box"] for g in self.groups for w in g["words"] if len(w["t"]) > 1 or w["t"].isdigit()]
        pool = [e for e in self.edges if not e["text"] and 6 <= e["w"] <= 120 and 6 <= e["h"] <= 120
                and 0.2 <= e["w"] / e["h"] <= 5]
        pool += self.glyphs
        pool += [{**f, "ch": R.chroma(f["fill"]), "text": False, "flat": True} for f in self.flats
                 if f["border"] is not None and 1 <= f["bw"] <= 2 and 6 <= f["w"] <= 24 and 6 <= f["h"] <= 24]
        # a mark inside another is a part of it (the dot of an "i"), unless the outer one is a frame around a
        # fill (a button's border): then the inner one is what is on the button
        frames = {id(b["edge"]) for b in self.boxes
                  if b["edge"] is not None and b["box"][2] >= 20 and b["box"][3] >= 20}
        kept = []
        for p in sorted(pool, key=lambda p: -p["w"] * p["h"]):
            pb = box(p)
            if any(R.meet(pb, wb) * 2 >= R.area(pb) for wb in word_boxes):
                continue
            if any(inside(pb, box(k), 1) and (id(k) not in frames or R.iou(pb, box(k)) >= 0.9) for k in kept):
                continue
            kept.append(p)
        self.pool = kept

    # --- the caret ---

    def find_carets(self) -> list[dict]:
        """12-13 (field test): where typing goes. A text caret is a thin upright stroke in a large plain area (the
        helper's ``strokes``) reaching above and below the letters beside it, or alone; a terminal's cursor a solid
        block about a letter's size, unlike the area around it. A letter's stem (l, I, 1) stops at the baseline of
        its neighbours, so it is none. An area with two or more such marks (an ASCII map's walls) has no caret: a
        screen shows one. Returns [{box, area}] (the area: the plain flat holding it)."""
        areas = sorted((f for f in self.flats if f["w"] >= 150 and f["h"] >= 60 and R.chroma(f["fill"]) <= 30),
                       key=lambda f: f["w"] * f["h"])

        def holder(b: Box):
            return next((f for f in areas if inside(b, box(f), 2)), None)

        marks: dict[int, tuple[dict, list[Box]]] = {}
        for x, y, w, h, top, low in self.raw.get("strokes") or []:
            if top >= 0 and not (top > y and low < y + h - 1):
                continue   # its neighbours reach its top or its bottom: a letter's stem
            area = holder((x, y, w, h))
            if top < 0 and area is not None and self.between_words((x, y, w, h), box(area)):
                continue
            if area is not None and not self.in_label_row((x, y, w, h)):
                marks.setdefault(id(area), (area, []))[1].append((x, y, w, h))
        for f in self.flats:
            fb = box(f)
            if 4 <= fb[2] <= 16 and 9 <= fb[3] <= 32 and fb[3] >= 1.3 * fb[2] and f["fr"] >= 0.95:
                area = holder(fb)
                if area is not None and abs(R.luma(f["fill"]) - R.luma(area["fill"])) >= 100 \
                        and not self.in_label_row(fb):
                    marks.setdefault(id(area), (area, []))[1].append(fb)
        return [{"box": found[0], "area": area} for area, found in marks.values() if len(found) == 1]

    def in_label_row(self, b: Box) -> bool:
        """12-14 (field test): is this mark one of a row of evenly spaced labels of its own height (a calendar's
        days, a keypad), not a caret? A caret stands against text (a word touching it, or within a letter's height),
        or on an empty line; a calendar's lone "1" stood 46 px from "2", "3", "4"... at one pitch, and the whole
        month was said as a text area with typing "after "1"". A one-letter word on the mark is the mark itself
        (OCR read it "1"), not text beside it."""
        h = b[3]
        cy = b[1] + h / 2
        items = [box(w) for line in self.raw["lines"] for w in line["words"]
                 if not (len(w["t"]) == 1 and w["t"] in STROKES and R.meet(box(w), b))]
        items += [box(c) for c in self.cands if not R.meet(box(c), b)]
        row = [ib for ib in items if abs(centre(ib)[1] - cy) <= 0.5 * h and 0.6 * h <= ib[3] <= 1.6 * h]
        if any(R.meet(ib, b) or R.gap(ib, b) <= max(4, 0.8 * h) for ib in row):
            return False   # text right against it: where a caret stands
        xs = sorted({round(centre(ib)[0]) for ib in row})
        me = centre(b)[0]
        left = [x for x in reversed(xs) if x < me - 1.5 * h]
        right_ = [x for x in xs if x > me + 1.5 * h]
        runs = [(left[1:2], left[0:1], [me]), ([me], right_[0:1], right_[1:2]), (left[0:1], [me], right_[0:1])]
        for a, m, z in runs:
            if a and m and z:
                one, two = abs(m[0] - a[0]), abs(z[0] - m[0])
                if abs(one - two) <= 0.2 * max(one, two):
                    return True
        return False

    def between_words(self, b: Box, area: Box) -> bool:
        """12-14 (review): a lone mark (no ink within 12 px of it) with words of its area on its rows on both sides
        is a divider ("Score: 120 | Level 2"), not a caret: a caret stands next to letters, at a line's end, or on an
        empty line."""
        sides = set()
        for line in self.raw["lines"]:
            for w in line["words"]:
                wb = box(w)
                if wb[1] < R.bottom(b) and R.bottom(wb) > b[1] and inside(wb, area, 2):
                    sides.add("left" if right(wb) <= b[0] else "right" if wb[0] >= right(b) else "on")
        return {"left", "right"} <= sides

    def uncaret(self, text: str, wb: Box) -> str:
        """12-13 (field test): OCR reads a caret drawn against a word as a letter ("lapple 12" for "|apple 12"):
        a stroke-like first letter where a thin caret stands, before the word's own ink, is taken off.

        12-14 (review): only where nothing says the letter is real. A real l, I or 1 right after the caret is a stroke
        of its own (the helper's ``strokes`` list it, a letter's stem); a block cursor is never read as one; and a
        last letter is never taken: "the hall|" read "the hal", "year 2021|" "year 202", after every word typed that
        ends so, and no caret read into a word's end was ever recorded."""
        for c in self.carets:
            cb = c["box"]
            if cb[2] > 2 or not R.meet((wb[0] - 16, wb[1], wb[2] + 32, wb[3]), cb):
                continue
            if len(text) > 1 and text[0] in STROKES and cb[0] - 3 <= wb[0] <= right(cb) + 12:
                reach = right(cb) + 0.6 * wb[3]
                stems = [st for st in self.raw.get("strokes") or [] if right(cb) < st[0] <= reach
                         and st[1] < R.bottom(cb) and st[1] + st[3] > cb[1]]
                if not stems:
                    return text[1:]
        return text

    def button_row(self, word: dict) -> bool:
        """12-13: OCR reads a row of small window buttons as one word, "00x": two or more small marks under a
        word of only 0, o and x are icons, not text."""
        if not 2 <= len(word["t"]) <= 4 or set(word["t"]) - set("0oOxX×_-"):
            return False
        wb = word["box"]
        small = [b for b in self.edges + self.flats
                 if 6 <= b["w"] <= 24 and 6 <= b["h"] <= 24 and inside(box(b), wb, 2)]
        return len(small) >= 2

    def free_groups(self) -> list[dict]:
        return [g for g in self.groups if id(g) not in self.used]

    def free_pool(self) -> list[dict]:
        return [p for p in self.pool if id(p) not in self.used]

    def add(self, kind: str, text: str = "", state=(), bbox: Box = (0, 0, 0, 0), **extra) -> Element:
        element = Element(kind, clean(text), tuple(state), tuple(int(v) for v in bbox))
        element.extra.update(extra)
        self.elements.append(element)
        return element

    def picture(self, element: Element, bbox: Box) -> None:
        """Its dHash and print: the candidate on its box, else the largest inside it."""
        best = max((c for c in self.cands if R.iou(box(c), bbox) >= 0.5), default=None,
                   key=lambda c: R.iou(box(c), bbox))
        if best is None:
            best = max((c for c in self.cands if inside(box(c), bbox, 1)), default=None, key=lambda c: c["w"] * c["h"])
        if best is not None:
            element.dh, element.fp = best["dh"], best.get("fp")
            element.extra["sd"] = best.get("sd", 0)
            element.extra["pbox"] = box(best)   # the hashed box: a print asked for later is of the same crop
            element.extra["cand"] = best        # its ink grid, for the look-words (look.py; 12-13, field test)

    def grid_cell(self, bb: Box) -> bool:
        """Is this box one of the grid's cells (its fill, or the outline around it)? 12-13 (review): on a board with
        lines between its cells, a cell is no button, toggle or object; what is in it is."""
        if self.grid is None:
            return False
        for i in self.grid.members:
            fb = box(self.flats[i])
            if (R.meet(bb, fb) >= 0.8 * max(R.area(bb), R.area(fb))
                    or (inside(bb, fb, 3) and inside(fb, bb, 3))):
                return True
        return False

    # --- windows ---

    def junk(self, g: dict) -> bool:
        """12-13: OCR reads a row of window buttons as "00x" or "x": a group mostly on icons is not text."""
        gb = g["box"]
        return sum(R.meet(gb, box(p)) for p in self.pool if inside(box(p), gb, 3)) * 2 >= R.area(gb)

    def find_windows(self) -> None:
        for g in self.groups:
            if self.junk(g):
                self.used.add(id(g))
        outlines = [box(e) for e in self.edges] + [b["box"] for b in self.boxes] + self.rects
        # 12-14 (live trial): selected text's highlight is no title bar (a line or two of it at the top of a text
        # view read as `new window "lamber amber"`)
        chosen = {id(sel["flat"]) for sel in self.selections}
        for w in R.title_bars([f for f in self.flats if id(f) not in chosen], self.free_groups(), outlines):
            for g in w["groups"]:
                self.used.add(id(g))
            el = self.add("window", w["title"], (), w["box"], bar=w["bar"])
            self.windows.append({"box": w["box"], "bar": w["bar"], "element": el})
        self.focus_window()

    def focus_window(self) -> None:
        """The window the capture's focus names is focused, and takes that title: OCR misreads a title ("*/sv/world"
        for "*/srv/world") and reads the window's buttons into it ("Save As 0 x"), and the focus string is exact.
        12-14 (live trial): a title had to hold the focus whole, so a misread one was not the focused window, the
        prompt said the title twice (the OCR one and the exact one), and a saved file's change report named the
        window twice. Every title holding the focus whole is focused (as before); else the one title most like it
        (``SAME_TITLE`` on the text squashed), when no other is as like it and it differs only by a misread
        (``_misread``)."""
        if not self.focus:
            return
        scores = [(self._title_score(w["element"].text), w["element"]) for w in self.windows]
        whole = [el for score, el in scores if score >= 1.0]
        if not whole:
            ranked = sorted(scores, key=lambda s: -s[0])
            if ranked and ranked[0][0] >= SAME_TITLE and (len(ranked) == 1 or ranked[1][0] < ranked[0][0] - 0.05) \
                    and self._misread(ranked[0][1].text):
                whole = [ranked[0][1]]
        for el in whole:
            el.state = ("focused",)
            if len(whole) == 1:
                el.text = clean(self.focus)

    def _misread(self, title: str) -> bool:
        """12-14 (review): a title that differs from the focus only as OCR differs, a character or two (at most a
        tenth of it) unmatched. A like title alone is not enough: "/srv/world/desk/notes.txt - Mousepad" is 0.8 like
        "/srv/world/desk/todo.txt - Mousepad", and another window of the same program, its own title unread, was
        renamed and focused."""
        squash = lambda s: "".join(s.split()).casefold()  # noqa: E731
        a, f = squash(title), squash(self.focus)
        same = sum(m.size for m in SequenceMatcher(None, a, f, autojunk=False).get_matching_blocks())
        return len(a) + len(f) - 2 * same <= max(2, len(f) // 10)

    def _title_score(self, title: str) -> float:
        squash = lambda s: "".join(s.split()).casefold()  # noqa: E731
        a, f = squash(title), squash(self.focus)
        if not a or not f:
            return 0.0
        if f in a and (len(f) >= 3 or f == a):   # 12-14 (review): a focus "x" is in "notes.txt", not its title
            return 1.0
        return SequenceMatcher(None, a, f, autojunk=False).ratio()

    # --- selected text ---

    def find_selections(self) -> None:
        """12-14 (live trial): selected text. After select-all, an editor's text lay on a blue fill: the fill made its
        window's client a scene area (`region blue (top)`, `region white (middle)`), a line or two of it at the top
        of the text view passed for a title bar (`new window "lamber amber"`), and nothing said the text was
        selected. A highlight is a colourful fill inside a plain area (the text view) with text starting right at
        its left edge (selected text begins where its highlight does; a title, a button's label or a list row's text
        after its icon stand off from their fill's edge), one or more line heights tall, and not the window's
        title. It makes no window, area or region; its text area says what is selected (``find_text_areas``)."""
        plain = [f for f in self.flats if f["w"] >= 150 and f["h"] >= 60 and R.chroma(f["fill"]) <= 30]
        for f in self.flats:
            fb = box(f)
            if R.chroma(f["fill"]) <= 30 or fb[2] < 8 or fb[3] < 8:
                continue
            holders = [g for g in plain if inside(fb, box(g), 3) and R.area(box(g)) > R.area(fb)]
            if not holders:
                continue
            texts = [g for g in self.groups if holds(fb, centre(g["box"]))]
            if not texts or not -2 <= min(g["box"][0] for g in texts) - fb[0] <= 6:
                continue
            rows = order_rows([((g["box"][1], R.bottom(g["box"])), g["box"][0], g) for g in texts])
            tall = statistics.median(g["h"] for g in texts)
            if fb[3] > (len(rows) + 1) * 2.2 * tall:
                continue   # a coloured panel with a few words in it, not lines of selected text
            if self.focus and any(self._title_score(g["text"]) >= SAME_TITLE for g in texts):
                continue
            holder = min(holders, key=lambda g: R.area(box(g)))
            self.selections.append({"box": fb, "flat": f, "holder": box(holder), "groups": texts})

    # --- menus and lists ---

    def find_stacks(self) -> None:
        """An open menu: a column of rows at a regular pitch on a panel, under the word that opened it. 12-13: a
        column with no opener is left alone (a table's column of times, a list): its rows are text, or items when
        an icon leads them."""
        menus: list[dict] = []
        # 12-14 (live trial): a column header is no opener of rows drawn on no panel: a file list of five rows
        # under "Name" was read as an open menu `new menu "Name": root`, and the list's folders as its items
        heads = {id(g) for _, row, _ in self.header_rows() for g in row}
        runs = sorted(R.stacks(self.free_groups()), key=lambda r: (r[0]["box"][0] // 8, r[0]["box"][1]))
        for run in runs:
            run = [g for g in run if id(g) not in self.used]   # a shortcut column, already taken by its rows
            if len(run) < 3:
                continue
            pitch = statistics.median([centre(b["box"])[1] - centre(a["box"])[1] for a, b in zip(run, run[1:])])
            panel = R.panel_of(run, self.boxes, pitch, self.W)
            # 12-13: a separator breaks a menu's pitch; the rows after it, in the same column just below, are
            # the same menu
            menu = next((m for m in menus if abs(m["x"] - run[0]["box"][0]) <= 4
                         and 0 < centre(run[0]["box"])[1] - m["last"] <= 3 * m["pitch"]), None)
            if menu is None:
                # a menu is drawn on a panel of its own; a column on none, under a column header, is a list
                drawn = R.drawn_panel(run, self.boxes, self.W) is not None
                opener = R.opener(panel, [g for g in self.free_groups() if drawn or id(g) not in heads], run)
                title = opener["text"] if opener is not None else self.submenu_of(panel, run, pitch)
                if opener is not None:
                    self.openers.append(opener["box"])
                if title is None:
                    continue
                menu = {"x": run[0]["box"][0], "pitch": pitch, "header": self.add("menu", title, (), panel)}
                menus.append(menu)
            else:
                panel = join([menu["header"].box, panel])
                menu["header"].box = panel
            menu["last"] = centre(run[-1]["box"])[1]
            family = ("menu", id(menu))
            for g in run:
                self.used.add(id(g))
                cy = centre(g["box"])[1]
                row = (panel[0], int(cy - pitch / 2), panel[2], int(pitch))
                item = self.add("item", g["text"], (), row, label=g["box"], family=family)
                item.ink = g["ink"]
                for other in self.free_groups():
                    ob = other["box"]
                    if abs(centre(ob)[1] - cy) <= 5 and ob[0] > right(g["box"]) + 8 and holds(panel, centre(ob)):
                        self.used.add(id(other))
                        # 12-13 (field test): kept, as typed ("Ctrl+S"): the prompt is keyboard-first
                        keys = R.shortcut(other["text"])
                        if keys:
                            item.extra["shortcut"] = keys
                            item.extra["keys_w"] = other["box"][2]
                            item.extra["keys_read"] = other["text"]
                for p in self.free_pool():
                    pb = box(p)
                    if (holds(row, centre(pb)) and pb[0] > panel[0] + 0.75 * panel[2] and pb[2] <= 14
                            and pb[3] <= 14):
                        self.used.add(id(p))
                        item.state += ("submenu",)
        self.mend_keys()
        self.panels = [m["header"].box for m in menus]
        self.menus = [m["header"] for m in menus]
        for e in self.elements:   # rows were cut before the panel grew
            if e.extra.get("family") and e.extra["family"][0] == "menu":
                m = next(m for m in menus if id(m) == e.extra["family"][1])
                pb = m["header"].box
                y0, y1 = max(e.box[1], pb[1]), min(R.bottom(e.box), R.bottom(pb))
                e.box = (pb[0], y0, pb[2], y1 - y0)

    def mend_keys(self) -> None:
        """12-14 (review): OCR swaps the glyphs a shortcut's key may be (I, l, | and 1; O and 0): "Ctrl+I" was read
        "CtrI+1" and the keyboard-first view said Ctrl+1. Such a key is settled by its word's width against the
        same menu's shortcuts with the same modifiers and a plain letter: 3 px or more narrower is a thin glyph,
        the letter I (an I is half a letter's width; a digit, an L or an O is about one); else it stays as read.
        With fewer than two to compare, a digit read beside a misread modifier ("CtrI+1") is not said at all (the
        item can still be clicked): a key that is only a guess is never stated."""
        keyed = [e for e in self.elements if e.extra.get("shortcut")]
        for e in keyed:
            mods, _, key = e.extra["shortcut"].rpartition("+")
            if key not in AMBIGUOUS_KEYS:
                continue
            widths = []
            for o in keyed:
                omods, _, okey = o.extra["shortcut"].rpartition("+")
                if (o is not e and o.extra.get("family") == e.extra.get("family") and omods == mods
                        and len(okey) == 1 and okey.isalpha() and okey not in AMBIGUOUS_KEYS):
                    widths.append(o.extra["keys_w"])
            if len(widths) >= 2:
                if key in THIN_KEYS and e.extra["keys_w"] <= statistics.median(widths) - 3:
                    e.extra["shortcut"] = f"{mods}+I" if mods else "I"
            elif key.isdigit() and mods and not all(m in e.extra["keys_read"] for m in mods.split("+")):
                del e.extra["shortcut"]

    def submenu_of(self, panel: Box, run: list[dict], pitch: float) -> str | None:
        """12-13 (review): a submenu opens to the side of its item, not under a word: an item marked ``submenu``
        whose right edge meets the panel's left edge (within 8 px) and whose row is the panel's first. Its text
        names the menu."""
        top = centre(run[0]["box"])[1]
        for e in self.elements:
            if (e.kind == "item" and "submenu" in e.state and abs(right(e.box) - panel[0]) <= 8
                    and abs(centre(e.box)[1] - top) <= pitch):
                return e.text
        return None

    # --- toggles ---

    def find_toggles(self) -> None:
        made: list[Box] = []
        for b in sorted(self.boxes, key=lambda b: -R.area(b["box"])):
            bb = b["box"]
            if any(inside(bb, m, 2) for m in made) or self.grid_cell(bb):
                continue
            state = R.toggle_state(b, self.boxes, self.edges)
            if state is not None and self.toggle(bb, state, made):
                self.used.add(id(b))
        # 12-13 (review): a plain square whose tick touches its border (a black tick on white, a light one on dark)
        # is one outline with the tick, its inside cut in pieces: no box above holds it
        for e in self.edges:
            eb = box(e)
            if any(inside(eb, m, 2) for m in made) or self.grid_cell(eb) or R.ticked_square(e, self.flats) is None:
                continue
            self.toggle(eb, "on", made)

    def toggle(self, bb: Box, state: str, made: list[Box]) -> bool:
        """A checkbox or radio at ``bb`` with its label to its right (an item already made, else a free group)."""
        cy = centre(bb)[1]
        ring = max((e for e in self.edges if inside(bb, box(e), 4) and R.area(box(e)) <= 2 * R.area(bb)),
                   default=None, key=lambda e: R.area(box(e)))
        outer = join([bb, box(ring)]) if ring is not None else bb
        labels = [e for e in self.elements if e.kind == "item" and abs(centre(e.extra["label"])[1] - cy)
                  <= bb[3] / 2 + 3 and 0 <= e.extra["label"][0] - right(bb) <= 2.5 * bb[3] + 4
                  and self.together(outer, e.extra["label"])]
        groups = [g for g in self.free_groups() if abs(centre(g["box"])[1] - cy) <= bb[3] / 2 + 3
                  and 0 <= g["box"][0] - right(bb) <= 2.5 * bb[3] + 4 and self.together(outer, g["box"])]
        if not labels and not groups:
            groups = self.swallowed(bb)
        if labels:
            item = labels[0]
            item.kind, item.state = "toggle", (state,) + item.state
            item.extra["check"] = outer
        elif groups:
            g = min(groups, key=lambda g: g["box"][0])
            self.used.add(id(g))
            el = self.add("toggle", g["text"], (state,), join([outer, g["box"]]), label=g["box"], check=outer)
            el.ink = g["ink"]
        else:
            return False
        made.append(outer)
        for p in self.free_pool():
            if R.iou(box(p), outer) >= 0.4 or inside(box(p), outer, 3):
                self.used.add(id(p))
        return True

    def together(self, square: Box, label: Box) -> bool:
        """12-14 (live trial): a toggle's square and its label share their smallest container: no outline, closed
        rect or fill (a bar's slot) holds the square without the label. A path bar's root button draws a hollow
        square (a drive) in a slot of its own, and the next slot's "srv" was read as its label: ``toggle "srv"
        (off)``, which she set out to "turn on". Such a square is that slot's picture (``find_buttons``)."""
        holders = [b for b in [x["box"] for x in self.boxes] + [box(e) for e in self.edges] + self.rects
                   if inside(square, b, 1) and R.area(b) >= 2 * R.area(square)]
        if not holders:
            return True
        return holds(min(holders, key=R.area), centre(label))

    def swallowed(self, bb: Box) -> list[dict]:
        """12-13 (field test): OCR may read a checkbox into its label (P3's "report.pdf" starts at the square's left
        edge, while the same drawing in scene D is read apart; a tick read as "v photo.png"): a group that starts on
        the square and runs on past it is its label, cut to start after it, a one-letter word on the square
        dropped."""
        cy = centre(bb)[1]
        for g in self.free_groups():
            gb = g["box"]
            if abs(centre(gb)[1] - cy) <= bb[3] / 2 + 3 and gb[0] <= bb[0] + 3 and right(gb) > right(bb) + 8:
                first = g["words"][0]
                if len(g["words"]) > 1 and len(first["t"]) == 1:
                    g["words"] = g["words"][1:]   # the square read as a letter of its own ("v photo.png")
                    g["text"] = clean(" ".join(w["t"] for w in g["words"]))
                    g["box"] = join(w["box"] for w in g["words"])
                    return [g]
                cut = right(bb) + 2
                g["box"] = (cut, gb[1], right(gb) - cut, gb[3])
                first["box"] = (cut, first["box"][1], max(1, right(first["box"]) - cut), first["box"][3])
                return [g]
        return []

    # --- tabs ---

    def find_tabs(self) -> None:
        """A row of at least two labels, each with a small mark to its right (a close button, an unsaved dot)
        before the next label: tabs. The one with a strong-coloured bar under it is selected."""
        groups = sorted(self.free_groups(), key=lambda g: g["box"][0])
        rows: list[list[dict]] = []
        for g in groups:
            row = next((r for r in rows if abs(centre(r[0]["box"])[1] - centre(g["box"])[1]) <= 4), None)
            (row.append(g) if row is not None else rows.append([g]))
        bars = [f for f in self.flats if f["h"] <= 5 and f["w"] >= 20 and R.saturated(f["fill"])]
        for row in rows:
            pairs = []
            for i, g in enumerate(row):
                limit = row[i + 1]["box"][0] if i + 1 < len(row) else g["box"][0] + 260
                marks = [p for p in self.free_pool() if 6 <= p["w"] <= 16 and 6 <= p["h"] <= 16
                         and abs(p["w"] - p["h"]) <= 2
                         and abs(centre(box(p))[1] - centre(g["box"])[1]) <= 6 and right(g["box"]) < p["x"] < limit]
                if marks:
                    pairs.append((g, min(marks, key=lambda p: p["x"])))
            if len(pairs) < 2:
                continue
            for g, mark in pairs:
                self.used.add(id(g))
                gx = centre(g["box"])[0]
                bar = next((f for f in bars if f["x"] <= gx <= f["x"] + f["w"]
                            and 0 <= f["y"] - R.bottom(g["box"]) <= 30), None)
                tab = self.add("tab", g["text"], ("selected",) if bar else (), join([g["box"], box(mark)]),
                               label=g["box"], family=("tabs", centre(g["box"])[1] // 8))
                tab.ink = g["ink"]
                tab.extra["mark"] = mark   # the close mark stays an icon of its own, said as the tab's (12-13)
                self.marks[id(mark)] = tab

    # --- buttons, fields, segmented bars ---

    def find_buttons(self) -> None:
        """Buttons and fields. First bars cut into slots (a path bar's crumbs, a dialog's row of buttons that
        share their borders): an outline or a closed rect 12-60 px tall that two or more fills of its height
        cover side by side. Then single boxes: an outline around a fill, or a fill unlike its surroundings."""
        bars = [box(e) for e in self.edges] + self.rects
        for rb in sorted(set(bars), key=lambda b: -b[2]):
            if not (12 <= rb[3] <= 60 and rb[2] >= 2 * rb[3]):
                continue
            slots = [b for b in self.boxes if b["flat"] is not None and inside(b["box"], rb, 1)
                     and b["box"][3] >= rb[3] - 6 and b["box"][2] >= 10 and R.area(b["box"]) < R.area(rb) * 0.95]
            slots.sort(key=lambda b: b["box"][0])
            slots = [s for i, s in enumerate(slots)
                     if not any(right(t["box"]) - s["box"][0] > 2 for t in slots[:i])]
            if len(slots) < 2 or sum(s["box"][2] for s in slots) < 0.7 * rb[2]:
                continue
            if any(self.grid_cell(s["box"]) for s in slots):
                continue
            for s in slots:
                if id(s) not in self.used:
                    self.button(s, family=("bar", rb), slot=rb)
                    self.used.add(id(s))
        for b in sorted(self.boxes, key=lambda b: R.area(b["box"])):
            bb = b["box"]
            if id(b) in self.used or not 16 <= bb[3] <= 60 or bb[2] < 16 or self.grid_cell(bb):
                continue
            if bb[2] > 400:   # only a field is that wide
                if (b["framed"] and self.entry(b) and bb[2] >= 4 * bb[3]
                        and not any(inside(bb, p, 2) for p in self.panels)):
                    self.field(b, [g for g in self.free_groups() if holds(bb, centre(g["box"]))][:1])
                continue
            if any(holds(w["bar"], centre(bb)) for w in self.windows) or any(inside(bb, p, 2) for p in self.panels):
                continue
            fill = R.parent_fill(self.boxes, self.boxes.index(b))
            if not (b["framed"] or (fill is not None and R.cdiff(b["fill"], fill) > 24)):
                continue
            self.button(b, family=("in", b.get("parent")))

    def entry(self, b: dict) -> bool:
        """A fill a field may have: plain and light, or (12-13, review: a dark theme) plain and unlike the fill
        around it."""
        fill = b["fill"]
        if R.chroma(fill) > 30:
            return False
        parent = R.parent_fill(self.boxes, self.boxes.index(b))
        # 12-14 (field test): a frame of its own, unlike its fill and unlike what lies around it: a plain grey
        # swatch on a list of colours is outlined only by the window's own colour, and was an empty field
        border = b.get("border")
        if border is None or R.cdiff(border, fill) <= 24 or (parent is not None and R.cdiff(border, parent) <= 24):
            return False
        if R.luma(fill) >= 200:
            return True
        return parent is not None and R.cdiff(fill, parent) > 24

    def button(self, b: dict, family, slot: Box | None = None) -> None:
        bb = b["box"]
        groups = [g for g in self.free_groups() if holds(bb, centre(g["box"]))]
        marks = [p for p in self.free_pool() if inside(box(p), bb, 1) and box(p) != bb]
        words = sum(len(g["words"]) for g in groups)
        # 12-13: a framed box holding only a smaller framed box is a frame around a button, not one
        marks = [p for p in marks if R.iou(box(p), bb) < 0.7]
        # a drop-down's arrow: a small flat mark (twice as wide as tall) at the box's right end
        arrow = next((p for p in marks if p["w"] <= 14 and p["h"] <= 10 and p["w"] >= 1.6 * p["h"]
                      and centre(box(p))[0] > bb[0] + 0.7 * bb[2] and (groups or len(marks) > 1)), None)
        icons = [p for p in marks if p is not arrow]
        shaped = b["framed"] and bb[2] >= 4 * bb[3] and self.entry(b) and arrow is None and slot is None
        entry = shaped and not icons
        # 12-14 (live trial): a field led by a picture (a search entry's magnifier), its text after it: was
        # `button "Q srv/world/desk/eagle-328.txt" (focused)`, so she never knew her typing had gone there
        lead = self.lead_picture(bb, icons, groups) if shaped and bb[2] >= 8 * bb[3] and len(groups) <= 1 else None
        if lead is not None:
            self.field(b, groups, lead=lead)
            return
        # 12-13 (review): a field by its shape, whatever it holds: its text starts at its left edge (a button's
        # label is centred), so "my notes.txt" or four tags in an entry are its value, not a button or nothing
        if entry and len(groups) <= 1 and (not groups or groups[0]["box"][0] - bb[0] <= 12):
            self.field(b, groups)
            return
        if len(groups) > 1 or words > 3:
            return
        # 12-13 (field test): one word away from the left edge of a box only 4-6x as wide as tall is a button's
        # label (P3's "Close" in 120x30), not a field's value; every field measured is >= 8x (250x28, 947x34)
        if entry and words <= 1 and (not groups or bb[2] >= 6 * bb[3]):
            self.field(b, groups)
            return
        if not groups and not icons:
            return
        self.used.add(id(b))
        for thing in groups + marks + [p for p in self.free_pool() if R.iou(box(p), bb) >= 0.7]:
            self.used.add(id(thing))   # its outline too: a button is not also an icon
        state = ("dropdown",) if arrow is not None else ()
        el = self.add("button", groups[0]["text"] if groups else "", state, bb, family=family, fill=b["fill"],
                      border=b["border"], inset=b.get("inset", 0))
        if groups:
            el.ink = groups[0]["ink"]
            el.extra["label"] = groups[0]["box"]
        else:
            icon = max(icons, key=lambda p: p["w"] * p["h"])
            colours = (icon.get("lo", b["fill"]), icon.get("hi", b["fill"]), icon.get("cc", b["fill"]))
            el.ink = max(abs(R.luma(c) - R.luma(b["fill"])) for c in colours)
            self.picture(el, bb)
            el.extra["icon"] = box(icon)
        if slot is not None:
            el.extra["slot"] = slot

    @staticmethod
    def lead_picture(bb: Box, icons: list[dict], groups: list[dict]) -> dict | None:
        """12-14 (live trial): the one small picture at a box's left end (within 16 px of it), with any text
        after it: a field's leading picture. None when there is another picture, or the text lies before it."""
        if len(icons) != 1:
            return None
        p = icons[0]
        pb = box(p)
        if pb[0] - bb[0] > 16 or pb[2] > 24 or pb[3] > 24 or pb[3] > bb[3]:
            return None
        if groups and right(groups[0]["box"]) <= right(pb) + 8:
            return None
        return p

    @staticmethod
    def past_picture(group: dict, pb: Box) -> str:
        """A field's text without what OCR read off its leading picture: a word of one character that begins on the
        picture is the picture ("Q srv/..."), and a longer one that does has its first character taken off
        ("Q/srv/..." is "/srv/...")."""
        words = [w["t"] for w in group["words"]]
        first = group["words"][0]
        if first["box"][0] < right(pb) - 2:
            words = words[1:] if len(first["t"]) == 1 else [first["t"][1:]] + words[1:]
        return clean(" ".join(words))

    def field(self, b: dict, inside_groups: list[dict], lead: dict | None = None) -> None:
        bb = b["box"]
        self.used.add(id(b))
        cy = centre(bb)[1]
        labels = [g for g in self.free_groups() if g not in inside_groups and abs(centre(g["box"])[1] - cy) <= bb[3] / 2
                  and 0 <= bb[0] - right(g["box"]) <= 80]
        label = max(labels, key=lambda g: g["box"][0]) if labels else None
        if label is not None:
            self.used.add(id(label))
        value = inside_groups[0]["text"] if inside_groups else ""
        if lead is not None:   # its picture is part of it, not an icon of its own, nor a letter of its text
            self.used.add(id(lead))
            if inside_groups:
                value = self.past_picture(inside_groups[0], box(lead))
        for g in inside_groups:
            self.used.add(id(g))
        state = ("empty",) if not value else ()
        if b["border"] is not None and R.saturated(b["border"]):
            state = ("focused",) + state
        el = self.add("field", label["text"] if label else value, state, bb, value=value, family=("field", 0))
        if lead is not None:
            el.extra["icon"] = box(lead)

    # --- table headers and list rows ---

    def header_rows(self):
        """Each row of column headers, as (the table's box, its header groups left to right, the pad before the
        first): a row of two or more labels just above a large box (within 30 px of its top, across its width),
        whose cells are drawn. Lazily, so ``find_headers`` takes each row's labels before the next table is tried."""
        tables = [b for b in [box(f) for f in self.flats] + self.rects if b[2] >= 200 and b[3] >= 100]
        for t in sorted(set(tables), key=lambda b: b[1]):
            heads = sorted((g for g in self.free_groups() if 4 <= t[1] - centre(g["box"])[1] <= 30
                            and t[0] <= g["box"][0] and right(g["box"]) <= right(t)), key=lambda g: g["box"][0])
            if len(heads) < 2 or abs(centre(heads[0]["box"])[1] - centre(heads[-1]["box"])[1]) > 4:
                continue
            pad = max(0, heads[0]["box"][0] - t[0])
            if pad > 24:
                continue
            # 12-13: and the cells are drawn: a rule along the box's top starts where a later cell starts (a
            # window's menu bar above its text area has no such breaks)
            hrules = [r for r in self.raw.get("rules") or [] if r["o"] == "h" and t[1] - 3 <= r["y"] <= t[1] + 1]
            if not any(abs(r["x"] - (g["box"][0] - pad)) <= 4 for r in hrules for g in heads[1:]):
                continue
            yield t, heads, pad

    def find_headers(self) -> None:
        """A row of column headers (``header_rows``): each one's cell runs from just before its label to the next
        cell. 12-13: the file chooser's Name / Size / Type / Modified; a column's sort arrow is part of its
        header."""
        for t, heads, pad in self.header_rows():
            cy = statistics.median(centre(g["box"])[1] for g in heads)
            half = t[1] - cy
            for i, g in enumerate(heads):
                x0 = g["box"][0] - pad
                x1 = heads[i + 1]["box"][0] - pad if i + 1 < len(heads) else right(t)
                cell = (x0, int(cy - half), x1 - x0, int(2 * half))
                self.used.add(id(g))
                el = self.add("text", g["text"], (), cell, label=g["box"], header=True, table=t)
                el.ink = g["ink"]
                for p in self.free_pool():
                    if holds(cell, centre(box(p))) and p["w"] <= 14 and p["h"] <= 14:
                        self.used.add(id(p))

    def widen_rows(self) -> None:
        """An item led by an icon is a row of a list: it reaches across the list, between the vertical rules on
        either side of it (a sidebar's edge, a pane's divider), so its box is the row one would click. Its click
        stays on the label."""
        rules = [r for r in self.raw.get("rules") or [] if r["o"] == "v"]
        for e in self.elements:
            if e.kind != "item" or not isinstance(e.extra.get("icon"), dict):
                continue
            cy = centre(e.box)[1]
            spans = [r for r in rules if r["y"] <= cy <= r["y"] + r["len"]]
            left = [r["x"] for r in spans if r["x"] < e.box[0]]
            right_ = [r["x"] for r in spans if r["x"] >= right(e.box)]
            if not left or not right_:
                continue
            x0, x1 = max(left) + 1, min(right_)
            h = e.box[3] + 9
            e.box = (x0, int(cy - h / 2), x1 - x0, h)
            e.extra["row"] = True
            self.fold_cells(e)

    def fold_cells(self, e: Element) -> None:
        """12-13 (field test): a list row's other cells (a file's size, its time) are part of the row, said with
        its item (``item "desk" (13:15)``), not things of their own numbered among the rows; they were read
        before or after their own row as fixed bands fell."""
        label = e.extra["label"]
        cells = sorted((g for g in self.free_groups() if holds(e.box, centre(g["box"]))
                        and g["box"][0] > right(label) + 8 and abs(centre(g["box"])[1] - centre(label)[1]) <= 8),
                       key=lambda g: g["box"][0])
        for g in cells[:MAX_CELLS]:
            self.used.add(id(g))
        if cells:
            e.extra["cells"] = [g["text"] for g in cells[:MAX_CELLS]]

    # --- the menu bar ---

    def find_menubar(self) -> None:
        """12-13 (field test): a window's menu bar is a row of openers, not text: three or more short labels (one
        or two words each) on the first row under the title bar, starting near the window's left edge. Each is an
        item that opens a menu (state ``menu``); the one whose menu is open now is ``open``, so she sees which of
        File, Edit, Search is the menu below."""
        for w in self.windows:
            wb, bar = w["box"], w["bar"]
            near = sorted((g for g in self.free_groups() if inside(g["box"], wb, 2)
                           and 0 <= g["box"][1] - R.bottom(bar) <= 40), key=lambda g: (g["box"][1], g["box"][0]))
            if not near:
                continue
            first = centre(near[0]["box"])[1]
            row = sorted((g for g in near if abs(centre(g["box"])[1] - first) <= 4), key=lambda g: g["box"][0])
            short = all(len(g["words"]) <= 2 and len(g["text"]) <= 16 for g in row)
            packed = all(b["box"][0] - right(a["box"]) <= 4 * a["h"] for a, b in zip(row, row[1:]))
            if len(row) < 3 or not short or not packed or row[0]["box"][0] - wb[0] > 60:
                continue
            # 12-14 (review): a menu's labels are words: digits, ":" or "/" are data (a game's "HP 12 Gold 37")
            if any(ch.isdigit() or ch in ":/" for g in row for ch in g["text"]):
                continue
            if self.heads_columns(row, wb):
                continue
            for g in row:
                self.used.add(id(g))
                state = ("menu", "open") if any(R.iou(g["box"], o) >= 0.8 for o in self.openers) else ("menu",)
                item = self.add("item", g["text"], state, g["box"], label=g["box"], family=("menubar", wb))
                item.ink = g["ink"]

    def heads_columns(self, row: list[dict], wb: Box) -> bool:
        """12-14 (review): a row whose words head columns of text is a table's or a calendar's header, not a menu
        bar ("PID User CPU Command" over rows of values, "Mo Tu We" over day numbers): some row below it, within
        150 px in its window, has text lined up (left within 4 px, or centre within 6) under two or more of its
        words. A menu bar has nothing under it but the window's content, which lines up under its first word at
        most: one line is one group."""
        under: list[tuple[float, int]] = []   # (centre y, which word of the row) of each text lined up under one
        for g in self.free_groups():
            gb = g["box"]
            if any(g is h for h in row) or not inside(gb, wb, 2) or not 0 < gb[1] - row[0]["box"][1] <= 150:
                continue
            for k, h in enumerate(row):
                hb = h["box"]
                if abs(gb[0] - hb[0]) <= 4 or abs(centre(gb)[0] - centre(hb)[0]) <= 6:
                    under.append((centre(gb)[1], k))
        return any(len({k for y, k in under if abs(y - y0) <= 4}) >= 2 for y0, _ in under)

    # --- sliders, level bars, scrollbars ---

    def find_meters(self) -> None:
        """12-13 (field test): a bar that shows an amount, said as a percentage, and a scrollbar, said by where its
        thumb is. All from outlines (or closed rects) and the fills inside them, nothing drawn by one toolkit:

        - a level bar (progress, health): a long low outline filled by two fills side by side, unlike each other;
          the left one's share of the length is the level;
        - a slider: the same with a thin track and a knob taller than it (its own fill, or one with the filled
          part); the knob's place along it is the level, and a click takes the knob, so it never moves it;
        - a scrollbar: a tall thin (or long low) outline holding one fill across most of its width, the thumb: where
          it lies says what is out of view, and a click pages towards what is hidden."""
        outlines = sorted(set([box(e) for e in self.edges if not e["text"]] + self.rects), key=lambda b: -R.area(b))
        made: list[Box] = []
        for ob in outlines:
            if not _long(ob) or any(R.meet(ob, m) for m in made) or any(inside(ob, p, 2) for p in self.panels):
                continue
            if self.grid is not None and inside(ob, self.grid.box, 4):
                continue   # a board's lines and cells are no bars
            if any(holds(ob, centre(g["box"])) for g in self.free_groups()):
                continue   # a bar with words in it is a title bar, a tab row, a button
            parts = sorted((f for f in self.flats if inside(box(f), ob, 2) and f["w"] >= 3 and f["h"] >= 3),
                           key=lambda f: f["x"])
            el = None
            if 3 <= ob[3] <= 28 and ob[2] >= 40 and ob[2] >= 6 * ob[3]:
                el = self.level(ob, parts)
            if el is None:
                el = self.scrollbar(ob, parts)
            if el is None:
                continue
            made.append(ob)
            for b in self.boxes:
                if inside(b["box"], ob, 2):
                    self.used.add(id(b))
            for p in self.pool:
                if inside(box(p), ob, 2):
                    self.used.add(id(p))

    def level(self, ob: Box, parts: list[dict]) -> Element | None:
        """A level bar or a slider in the outline ``ob`` (``find_meters``), or None."""
        thin = [f for f in parts if f["h"] <= 0.6 * ob[3] and f["w"] >= 0.15 * ob[2]]
        tall = [f for f in parts if f["h"] >= 0.8 * ob[3]]
        if thin and tall:   # a slider: its knob is the part taller than the track
            if len(tall) > 1:
                return None
            k = tall[0]
            if k["w"] <= 1.6 * ob[3]:
                x = centre(box(k))[0]
            elif abs(k["x"] - ob[0]) <= 3 and k["fr"] < 0.7:
                x = k["x"] + k["w"] - ob[3] / 2   # the knob is one fill with the part before it
            else:
                return None
            knob = (int(x - ob[3] / 2), ob[1], ob[3], ob[3])
            return self.meter("slider", ob, (x - ob[0]) / ob[2], click=centre(knob))
        if len(parts) != 2 or any(f["fr"] < 0.9 or f["h"] < 0.6 * ob[3] for f in parts):
            return None
        a, b = parts
        if (abs(a["x"] - ob[0]) > 3 or abs(right(box(b)) - right(ob)) > 3 or abs(right(box(a)) - b["x"]) > 3
                or R.cdiff(a["fill"], b["fill"]) <= 40):
            return None
        return self.meter("bar", ob, (right(box(a)) - ob[0]) / ob[2])

    def scrollbar(self, ob: Box, parts: list[dict]) -> Element | None:
        """A scrollbar in the outline ``ob`` (``find_meters``), or None."""
        upright = 6 <= ob[2] <= 24 and ob[3] >= 60 and ob[3] >= 5 * ob[2]
        flat = 6 <= ob[3] <= 24 and ob[2] >= 60 and ob[2] >= 5 * ob[3]
        if not (upright or flat):
            return None
        long_, across = (3, 2) if upright else (2, 3)
        thumbs = [f for f in parts if box(f)[across] >= 0.5 * ob[across] and 8 <= box(f)[long_] <= 0.9 * ob[long_]]
        if len(thumbs) != 1:
            return None
        tb = box(thumbs[0])
        start = ob[long_ - 2]
        first, last = (tb[long_ - 2] - start) / ob[long_], (tb[long_ - 2] + tb[long_] - start) / ob[long_]
        before, after = first > 0.05, last < 0.95   # a track has a margin at its ends
        words = ("above", "below") if upright else ("left", "right")
        if before and after:
            where = f"in the middle, more {words[0]} and {words[1]}"
        elif after:
            where = f"at the {'top' if upright else 'left'}, more {words[1]}"
        elif before:
            where = f"at the {'bottom' if upright else 'right'}, more {words[0]}"
        else:
            return None   # the thumb fills it: nothing is out of view
        # a click on the track past the thumb pages towards what is hidden
        mid = (tb[long_ - 2] + tb[long_] + start + ob[long_]) / 2 if after else (start + tb[long_ - 2]) / 2
        point = (centre(ob)[0], mid) if upright else (mid, centre(ob)[1])
        el = self.add("scrollbar", "", (), ob, where=where)
        el.extra["point"] = point
        return el

    def meter(self, kind: str, ob: Box, share: float, click=None) -> Element:
        """A slider or a level bar at ``share`` of its length, named by the label to its left (as a field's) or
        just above it."""
        cy = centre(ob)[1]
        labels = [g for g in self.free_groups() if (abs(centre(g["box"])[1] - cy) <= max(ob[3], g["box"][3]) / 2 + 2
                                                    and 0 <= ob[0] - right(g["box"]) <= 80)
                  or (0 <= ob[1] - R.bottom(g["box"]) <= 12 and abs(g["box"][0] - ob[0]) <= 12)]
        label = max(labels, key=lambda g: g["box"][1] + g["box"][0] / 10000) if labels else None
        if label is not None:
            self.used.add(id(label))
        el = self.add(kind, label["text"] if label else "", (), ob, level=round(100 * min(1.0, max(0.0, share))))
        if label is not None:
            el.ink = label["ink"]
        if click is not None:
            el.extra["point"] = click
        return el

    # --- text areas ---

    def find_text_areas(self) -> None:
        """12-13 (field test): the area a caret or a terminal's cursor is in is where typing goes; it is one thing
        (a ``field`` marked ``textarea``), said with where the caret stands: on which line, before or after which text.
        Not in a menu, a board or a map, nor on a button or an icon."""
        for c in self.carets:
            cb, ab = c["box"], box(c["area"])
            point = centre(cb)
            if any(holds(p, point) for p in self.panels) or (self.grid is not None and holds(self.grid.box, point)):
                continue
            # a map's stroke is no caret; a screen with no window (a terminal full screen) is a scene area only as
            # a fallback, so there a caret counts in an area that holds text
            if self.in_scene(point) and (self.windows or not any(holds(ab, centre(g["box"])) for g in self.groups)):
                continue
            if any(e.kind in ("button", "icon", "toggle", "tab", "field") and holds(e.box, point)
                   for e in self.elements):
                continue
            el = self.add("field", "", (), ab, textarea=True, caret=cb, typing=self.typing_at(cb, ab), label=cb)
            el.extra["point"] = point   # clicked at the caret, so a click never moves it
            selected = self.selected_in(ab)
            if selected:
                el.extra["selected"] = selected

    def find_still_text_areas(self) -> None:
        """12-14 (live trial): a text area whose caret is not in this frame. A caret blinks, and it is hidden while
        text is selected: on the frames of an editor with its words in view (blink off) and with all of them
        selected, no text area was said at all. A plain area holding selected text is one (its highlight says so);
        so is the focused window's main plain area when it holds only text, set at its top left as a text view's
        lines are, and nothing to click (a dialog's body holds its buttons, a list its items). Said with what is
        selected, else "caret not seen"; clicked just after its last text (where the caret goes). 12-14 (review):
        and it fills most of its window (``TEXT_VIEW``), as an editor's does: a dialog's plain list of names, only
        text, at 44% of its window was a "text area" too, and a read-only pane or list is no place to type."""
        done = [e.box for e in self.elements if e.extra.get("textarea")]
        focused = [w["box"] for w in self.windows if "focused" in w["element"].state]
        plain = [f for f in self.flats if f["w"] >= 150 and f["h"] >= 60 and R.chroma(f["fill"]) <= 30]
        seen: list[Box] = []
        for f in sorted(plain, key=lambda f: -f["area"]):
            ab = box(f)
            if any(R.iou(ab, d) >= 0.8 or inside(ab, d, 2) or inside(d, ab, 2) for d in done + seen):
                continue
            point = centre(ab)
            if any(holds(p, point) for p in self.panels) or (self.grid is not None and holds(self.grid.box, point)) \
                    or self.in_scene(point):
                continue
            mine = [e for e in self.elements if holds(ab, centre(e.box)) and e.kind not in HEADERS]
            texts = [e for e in mine if e.kind == "text"]
            if not texts or len(texts) != len(mine):
                continue
            selected = self.selected_in(ab)
            if not selected:
                window = next((w for w in focused if inside(ab, w, 2)), None)
                first = min(texts, key=lambda e: (e.box[1], e.box[0]))
                tall = statistics.median(e.box[3] for e in texts)
                if window is None or R.area(ab) < TEXT_VIEW * R.area(window) \
                        or min(e.box[0] for e in texts) - ab[0] > 12 or first.box[1] - ab[1] > 2 * tall + 4:
                    continue
            last = max(texts, key=lambda e: (R.bottom(e.box), e.box[0]))
            el = self.add("field", "", (), ab, textarea=True, typing="", label=(ab[0], ab[1], 1, 1))
            el.extra["selected" if selected else "unseen"] = selected or True
            el.extra["point"] = (min(right(last.box) + 3, right(ab) - 2), centre(last.box)[1])
            seen.append(ab)

    def selected_in(self, ab: Box) -> str:
        """What of the area's text is selected: "all", the selected words (a line's joined by spaces, lines by
        " / "), or "" for none."""
        bands = [sel["box"] for sel in self.selections if inside(sel["box"], ab, 3)]
        if not bands:
            return ""
        groups = [g for g in self.groups if holds(ab, centre(g["box"]))]
        lines, every = [], True
        for g in sorted(groups, key=lambda g: (g["box"][1], g["box"][0])):
            words = [w["t"] for w in g["words"] if any(holds(b, centre(w["box"])) for b in bands)]
            every = every and len(words) == len(g["words"])
            if words:
                lines.append(" ".join(words))
        if not lines:
            return ""
        return "all" if every else " / ".join(lines)

    def typing_at(self, cb: Box, ab: Box) -> str:
        """Where the caret is among the text of its area, by the rows she reads them in (order.py): "first line,
        before "apple 12"", "last line, after "aether@localhost:/srv/world$"", "an empty line below "river 45"",
        "empty". Lines are not counted: OCR's boxes join two lines now and then, and a wrong number misleads."""
        texts = [e for e in self.elements if e.kind in ("text", "item") and holds(ab, centre(e.box))]
        if not texts:
            return "empty"
        caret = Element("field", box=cb)
        lines = order_rows([(band(e), e.box[0], e) for e in texts] + [(band(caret), cb[0], caret)])
        k = next(i for i, row in enumerate(lines) if any(u[2] is caret for u in row))
        mine = [u[2] for u in lines[k] if u[2] is not caret]
        if not mine:
            return f"an empty line below {_said(lines[k - 1][0][2].text)}" if k else "an empty line at the top"
        which = "first line, " if k == 0 else "last line, " if k == len(lines) - 1 else ""
        e = min(mine, key=lambda e: abs(centre(e.box)[0] - centre(cb)[0]))
        if cb[0] <= e.box[0] + 2:
            return f"{which}before {_said(e.text)}"
        if cb[0] >= right(e.box) - 2 or right(e.box) - right(cb) <= 3:   # a block cursor read into the word
            return f"{which}after {_said(e.text)}"
        at = round((cb[0] - e.box[0]) / max(1, e.box[2]) * len(e.text))
        return f"{which}in {_said(e.text)} after {_said(e.text[:at], 20)}"

    # --- icons, text, objects ---

    def scene_areas(self) -> list[Box]:
        """Where the scene pass (grid, objects, regions) runs. The whole frame when no window is on it; else the
        board (a grid), and each window's client area (below its title bar) that is mostly colourful fills, a map.
        12-13 (review): every game in the VM runs inside the window manager's frame, so "no window" alone left a
        board in a window as nameless icons; a text area or a dialog has no such fills."""
        if not self.windows:
            return [self.screen]
        areas = [self.grid.box] if self.grid is not None else []
        for w in self.windows:
            wb, bar = w["box"], w["bar"]
            client = (wb[0], R.bottom(bar), wb[2], R.bottom(wb) - R.bottom(bar))
            if client[3] <= 0 or any(R.meet(client, a) for a in areas):
                continue
            chosen = {id(sel["flat"]) for sel in self.selections}   # 12-14 (live trial): selected text is no map
            big = [f for f in self.flats if inside(box(f), client, 2) and f["area"] >= 0.015 * self.W * self.H
                   and id(f) not in chosen]
            if sum(f["area"] for f in big if R.saturated(f["fill"])) >= 0.15 * R.area(client):
                areas.append(client)
        return areas

    def in_scene(self, point) -> bool:
        return any(holds(a, point) for a in self.areas)

    def find_icons(self) -> None:
        for p in self.free_pool():
            pb = box(p)
            pc = centre(pb)
            if self.grid_cell(pb):
                continue   # a board's cell outline: neither an icon nor a label's (12-13, review)
            # an icon just left of a label is that label's (a folder before "desk"): folded into the item
            # 12-13: an icon as tall as the text at least, and not a flat arrow (a column's sort mark is not "Size")
            row = [g for g in self.groups if abs(centre(g["box"])[1] - pc[1]) <= max(pb[3], g["box"][3]) / 2 + 2
                   and 0 <= g["box"][0] - right(pb) <= 32 and pb[3] >= 0.8 * g["h"] and pb[2] >= 0.5 * pb[3]
                   and pb[3] >= 0.5 * pb[2]]
            target = None
            if row:
                g = min(row, key=lambda g: g["box"][0])
                target = next((e for e in self.elements if e.extra.get("label") == g["box"]), None)
                if target is None and id(g) not in self.used:
                    self.used.add(id(g))
                    target = self.add("item", g["text"], (), join([pb, g["box"]]), label=g["box"],
                                      family=("list", pb[0] // 8))
                    target.ink = g["ink"]
            if target is not None and target.kind in ("item", "text", "toggle"):
                self.used.add(id(p))
                if target.kind == "text":
                    target.kind = "item"
                holder = Element("icon", box=pb)
                self.picture(holder, pb)
                target.extra["icon"] = {"box": pb, "dh": holder.dh, "fp": holder.fp, "sd": holder.extra.get("sd", 0),
                                        "shape": shape_of(holder.extra.get("cand"))}
                continue
            if self.in_scene(pc):
                continue   # left for the scene pass
            self.used.add(id(p))
            el = self.add("icon", "", (), pb)
            self.picture(el, pb)
            if id(p) in self.marks:
                el.extra["tab"] = self.marks[id(p)].text

    def find_text(self) -> None:
        icons = [e.box for e in self.elements if e.kind in ("icon", "button", "toggle")]
        for g in self.free_groups():
            gb = g["box"]
            covered = sum(R.meet(gb, b) for b in icons)
            if covered * 2 >= R.area(gb):   # 12-13: OCR reads a row of window buttons as "00x": not text
                self.used.add(id(g))
                continue
            self.used.add(id(g))
            el = self.add("text", g["text"], (), gb, label=gb)
            el.ink = g["ink"]
            if g.get("grid"):   # 12-14: its row and columns in a monospaced region (a map's glyphs by column)
                el.extra["grid"] = g["grid"]

    def find_scene(self) -> None:
        """A board, a map, a drawing (``scene_areas``): the grid if there is one, objects on it or on the regions,
        and the regions themselves by colour."""
        members = set(self.grid.members) if self.grid else set()
        if self.grid is not None:
            self.add("grid", f"{self.grid.cols}x{self.grid.rows}", (), self.grid.box)
        objects = 0
        for p in self.free_pool():
            pb = box(p)
            area = next((a for a in self.areas if holds(a, centre(pb))), None)
            if area is None or self.grid_cell(pb):   # 12-13 (review): a cell's own outline is not a thing on it
                continue
            if self.grid is None and pb[2] * pb[3] > 0.25 * R.area(area):
                continue
            bodies = [f for f in self.flats if inside(box(f), pb, 2) and f["area"] * 4 >= R.area(pb)
                      and self.flats.index(f) not in members]
            body = max(bodies, key=lambda f: f["area"], default=None)
            under = (cell_fill(self.flats, self.grid, centre(pb)) if self.grid and holds(self.grid.box, centre(pb))
                     else None)
            if body is None:
                # 12-13: a gap in a faint outline (white on a cream square) let its inside run into the cell:
                # the outline's own row-by-row fill stands in, coloured by its colour farthest from the cell
                if "fr" not in p:
                    continue
                colours = [p["lo"], p["hi"], p["cc"]]
                fill = max(colours, key=lambda c: R.cdiff(c, under)) if under is not None else p["cc"]
                body = {"fr": p["fr"], "pr": p["pr"], "pc": p["pc"], "w": p["w"], "h": p["h"], "fill": fill}
            hollow = under is not None and R.cdiff(body["fill"], under) <= 30
            outline = p if "fr" in p and p is not body else None
            if under is None:
                # 12-14 (field test): never a thing coloured by what lies around it (the white inside of a dark "6"
                # was a "white disc"), nor a character OCR left beside a word on its line (it is text)
                around = self.around(pb, body)
                if around is not None and R.cdiff(body["fill"], around) <= 30:
                    ink = [c for c in (p.get("lo"), p.get("hi"), p.get("cc")) if c is not None]
                    if not ink or max(R.cdiff(c, around) for c in ink) <= 30 or self.beside_word(pb):
                        continue
                    body = {**body, "fill": max(ink, key=lambda c: R.cdiff(c, around))}
                elif self.beside_word(pb):
                    continue
            self.used.add(id(p))
            # 12-14 (field test): two things that touch side by side (P4's two red discs) are one outline with a
            # waist: each half is said as its own thing, the halves measured as the whole
            split = R.halves(pb, body)
            for part, measure in split or [(pb, body)]:
                colour = R.colour_word(body["fill"])
                words = self.shape_words(part, measure, None if split else outline)
                look = f"{colour} ring" if hollow else f"{colour} {words}"
                el = self.add("object", look, (), part, look=look, area=area)
                if part == pb:
                    self.picture(el, pb)
                objects += 1
        # 12-14 (field test): a window's client area of colourful fills says its regions even with nothing on them
        # (a list of colour swatches); the whole frame, taken only for want of a window, does not
        if not objects and self.grid is None and all(a == self.screen for a in self.areas):
            return
        regions: dict[str, list[dict]] = {}
        chosen = {id(sel["flat"]) for sel in self.selections}
        for i, f in enumerate(self.flats):
            if i in members or f["area"] < 0.015 * self.W * self.H or id(f) in chosen:
                continue
            if not any(inside(box(f), a, 2) for a in self.areas):
                continue
            if self.window_ground(f):
                continue
            if self.grid is not None and (inside(box(f), self.grid.box, 2) or inside(self.grid.box, box(f), 2)):
                continue
            regions.setdefault(R.colour_word(f["fill"]), []).append(f)
        for word, parts in regions.items():
            for piece in self.touching(parts):
                whole = join(box(f) for f in piece)
                big = max(piece, key=lambda f: f["area"])
                el = self.add("region", word, (), whole, part=box(big))
                el.extra["area"] = sum(f["area"] for f in piece)

    def window_ground(self, f: dict) -> bool:
        """12-14 (field test): a window's own plain body (a grey or white fill that is its whole client area) is what
        its things lie on, not a region: with regions said in a window even with no object on them, a game's
        status window gained `region white (middle)`. A map's ground (a colourful fill) and a frame with no window
        keep theirs."""
        if R.chroma(f["fill"]) > 30:
            return False
        fb = box(f)
        return any(a != self.screen and inside(fb, a, 2) and inside(a, fb, 2) for a in self.areas)

    def around(self, pb: Box, body: dict):
        """The colour a thing lies on: the fill of the smallest flat holding its box that is not its own inside."""
        holders = [f for f in self.flats if f is not body and inside(pb, box(f), 0) and R.area(box(f)) > R.area(pb)]
        return min(holders, key=lambda f: f["area"])["fill"] if holders else None

    def beside_word(self, pb: Box) -> bool:
        """12-14 (field test): a mark of a letter's height on a line of text, right after or before a word (within a
        letter's height): a character OCR did not read as such ("sun 3" lost its "3" to an icon, then an object)."""
        for g in self.groups:
            gb, h = g["box"], g["h"]
            if (abs(centre(gb)[1] - centre(pb)[1]) <= 0.35 * max(h, pb[3]) and 0.75 * h <= pb[3] <= 1.6 * h
                    and pb[2] <= 1.2 * pb[3] and not R.meet(gb, pb) and R.gap(gb, pb) <= h):
                return True
        return False

    @staticmethod
    def touching(parts: list[dict]) -> list[list[dict]]:
        """Fills of one colour word grouped when they lie close for their size (a gap of at most half the shorter
        side of the thinner one: a road across a field, a bridge over a river). 12-14 (field test): one region per
        colour word joined the "rust 9" bar to the "orange 2" bar 148 px above it (bars 20 px tall), a box over five
        other colours, said as one orange region."""
        def close(a: dict, b: dict) -> bool:
            return R.gap(box(a), box(b)) <= max(2, 0.5 * min(a["w"], a["h"], b["w"], b["h"]))

        groups: list[list[dict]] = []
        for f in parts:
            near = [g for g in groups if any(close(f, o) for o in g)]
            for g in near:
                groups.remove(g)
            groups.append([f] + [o for g in near for o in g])
        return groups

    @staticmethod
    def shape_words(part: Box, measure: dict, outline: dict | None) -> str:
        """An object's shape word and, for a pointed one, where it points (12-14, field test). A small thing's
        inside loses its rim to the edge, so a coin of 12 px read as a blob where one of 18 px was a disc: there the
        outline's own row fill says it, so one drawing gets one word at any size."""
        word = R.shape(measure)
        if word == "blob" and outline is not None and min(part[2], part[3]) <= 24 and R.shape(outline) != "blob":
            word = R.shape(outline)
        if word in ("triangle", "blob"):
            heading = R.heading(measure) or (R.heading(outline) if outline is not None else None)
            if heading:
                return f"{word} pointing {heading}"
        return word

    def neighbours(self) -> None:
        """12-14 (field test): an object right beside another is said with it ("left of red disc"): which one is
        next to which is what a map is read for, and nine coarse places could not tell."""
        objects = [e for e in self.elements if e.kind == "object"]
        for e in objects:
            close = [(R.gap(e.box, o.box), o) for o in objects if o is not e]
            close = [(g, o) for g, o in close if g <= 0.5 * min(max(e.box[2:]), max(o.box[2:]))]
            if close:
                e.extra["near"] = f"{R.side_of(e.box, min(close, key=lambda c: c[0])[1].box)} " \
                                  f"{min(close, key=lambda c: c[0])[1].text}"

    # --- states that need siblings ---

    def sibling_states(self) -> None:
        families: dict = {}
        for e in self.elements:
            fam = e.extra.get("family")
            if fam is not None and e.kind in ("item", "button", "tab", "toggle"):
                families.setdefault(repr(fam), []).append(e)
        for members in families.values():
            if len(members) < 2:
                continue
            for e in members:
                others = [o for o in members if o is not e]
                usual = statistics.median(o.ink for o in others)
                # 12-13: contrast against the box's own background, so white on blue is as strong as black on
                # white; a disabled label has under ~0.6 of its siblings' (GTK's grey: 0.47-0.52)
                if usual > 0 and e.ink <= 0.62 * usual and "disabled" not in e.state:
                    e.state += ("disabled",)
            fills = [tuple(e.extra["fill"]) for e in members if e.extra.get("fill") is not None]
            if len(fills) == len(members) and all(e.kind == "button" for e in members):
                for e in members:
                    others = [tuple(o.extra["fill"]) for o in members if o is not e]
                    common = max(set(others), key=others.count)
                    if R.cdiff(e.extra["fill"], common) > 40:
                        if len(members) > 2:
                            e.state += ("selected",)   # one of a row drawn unlike the rest: toggled, current
                        elif R.saturated(e.extra["fill"]) and not R.saturated(common):
                            # two unlike buttons (OK and Cancel) have no majority: the strong colour marks the
                            # default one
                            e.state += ("selected",)
                borders = [e.extra.get("border") for e in members]
                for e in members:
                    b = e.extra.get("border")
                    if b is not None and R.saturated(b) and not any(o is not None and R.saturated(o)
                                                                    for o in borders if o is not b):
                        e.state += ("focused",)
            # a focus ring inside a button leaves its fill smaller than its siblings' (12-13, the dialog's
            # default Save: a dotted ring inset 2 px): in a row of buttons of about one size, the one inset on both
            # sides has the focus
            row = [e for e in members if e.kind == "button" and abs(centre(e.box)[1] - centre(members[0].box)[1]) <= 3]
            if len(row) >= 2 and len(row) == len(members):
                hs, ws = statistics.median(e.box[3] for e in row), statistics.median(e.box[2] for e in row)
                for e in row:
                    if (e.box[3] <= hs - 2 and e.box[2] <= ws - 2 and max(e.box[2] for e in row) <= 1.3 * ws
                            and "focused" not in e.state):
                        e.state += ("focused",)

    # --- order, numbers, zones, clicks ---

    # --- a dialog in front ---

    def owners(self, w: dict) -> list[dict]:
        """The larger windows that wholly hold this one: where a transient dialog is put (12-14, review). An ordinary
        window that only crosses another's edge has none."""
        return [o for o in self.windows if o is not w and R.area(o["box"]) > R.area(w["box"])
                and inside(w["box"], o["box"], 8)]

    def asks(self, w: dict) -> bool:
        """12-14 (review): does a window read as a question: a row of two or more buttons across the lower part of
        it (its answers) and few buttons else, no menu bar, no text area, no grid of characters? A calculator or a
        terminal over an editor is wholly inside it as a dialog is (this window manager centres every new window),
        but is no question to answer."""
        wb, bar = w["box"], w["bar"]
        mine = [e for e in self.elements if e is not w["element"] and holds(wb, centre(e.box))]
        if any(e.extra.get("textarea") or e.extra.get("grid") or "menu" in e.state for e in mine):
            return False
        buttons = [e for e in mine if e.kind == "button" and e.text]
        if not buttons:
            return False
        low = max(centre(e.box)[1] for e in buttons)
        answers = [e for e in buttons if abs(centre(e.box)[1] - low) <= 6]
        client = R.bottom(wb) - R.bottom(bar)
        return len(answers) >= 2 and low >= R.bottom(bar) + 0.6 * client and len(buttons) <= len(answers) + 2

    def dialog(self) -> tuple[dict | None, list[dict]]:
        """The dialog in front, if any, and the windows that hold it: the smallest window wholly inside a larger
        one that reads as a question (``asks``). 12-13 (field test) took any smaller window that met a larger one,
        so a small ordinary window over an editor hid the editor behind "answer it first"."""
        found = [w for w in self.windows if self.owners(w) and self.asks(w)]
        if not found:
            return None, []
        w = min(found, key=lambda w: R.area(w["box"]))
        return w, self.owners(w)

    def finish(self) -> tuple[list[Element], Box | None]:
        found, owners = self.dialog()
        dialog = found["element"] if found else None
        top = self.panels[-1] if self.panels else (dialog.box if dialog is not None else None)
        for e in self.elements:
            window = next((w["box"] for w in sorted(self.windows, key=lambda w: R.area(w["box"]))
                           if inside(e.box, w["box"], 2) and e.kind != "window"), None)
            holder = window or self.screen
            # 12-13 (review): anything on the board is placed by its cell (a minesweeper's digits are text)
            if self.grid is not None and e.kind not in HEADERS and self.grid.cell(centre(e.box)):
                e.at = self.grid.cell(centre(e.box))
            elif e.kind == "object" and e.extra.get("area"):   # 12-14: on a map, a tenth of it ("x4 y7")
                e.at = R.place(e.box, e.extra["area"])
            elif e.kind not in HEADERS:
                e.at = R.zone(e.box, holder)
            label = e.extra.get("label")
            if e.kind == "field":
                e.click = (e.box[0] + 12, round(centre(e.box)[1]))
            elif e.kind == "toggle" and e.extra.get("check"):
                e.click = tuple(round(v) for v in centre(e.extra["check"]))
            elif e.kind in ("item", "text", "tab") and isinstance(label, tuple):
                e.click = tuple(round(v) for v in centre(label))
            else:
                e.click = tuple(round(v) for v in centre(e.box))
            if e.extra.get("point"):   # a slider's knob, a scrollbar's track past its thumb, the caret
                e.click = tuple(round(v) for v in e.extra["point"])
            if e.kind in ("icon", "object") or (e.kind == "button" and not e.text):
                # 12-14 (field test, vocabulary): its shape and its spot in its window's title bar, by which a
                # greyed picture of a named one is known
                e.extra["shape"] = shape_of(e.extra.get("cand"))
                e.extra["spot"] = spot_of(e.box, window)
                e.extra["home"] = window
        self.name_pictures()
        if self.vocab is not None:
            self.teach_labels()

        behind = self.behind(dialog, [o["box"] for o in owners])
        groups = self.reading_groups(behind, dialog)
        # 12-14 (review): what lies in no window, after a window's or a menu's things, is said as such (render),
        # else it reads as the last window's
        if any(h is not None and members for h, members in groups[:-1]):
            for e in groups[-1][1]:
                e.extra["loose"] = True
        sequence = [e for _, members in groups for e in members]
        # 12-14 (field test, dense terminals): past MAX_ELEMENTS, left out as render leaves things out over its
        # budget (``drop_order``): the cut kept the first 60 in reading order, so a full terminal lost its newest
        # rows and its prompt, and she read old output as the latest
        at = {id(e): k for k, e in enumerate(sequence)}
        area = focus_area(self.elements, top, self.W, self.H)
        dropped = drop_order(sequence, top, area, pos=lambda e: at[id(e)])[:max(0, len(sequence) - MAX_ELEMENTS)]
        chosen = set(map(id, sequence)) - set(map(id, dropped))
        n = 0
        ordered: list[Element] = []
        grid = next((e for e in self.elements if e.kind == "grid"), None)
        for header, members in groups:
            if header is not None:
                ordered.append(header)
            for e in members:
                if id(e) not in chosen:
                    continue
                if grid is not None and all(h is not grid for h in ordered) and holds(grid.box, centre(e.box)):
                    ordered.append(grid)   # a board's header right before what is on it
                n += 1
                e.id = n
                ordered.append(e)
        # the headers no thing brought in (an empty window, a board with nothing on it), then what is behind a
        # dialog: kept for the change report and the summary line, never numbered
        placed = set(map(id, ordered))
        ordered += [h for h in self.elements if h.kind in HEADERS and id(h) not in behind and id(h) not in placed]
        for e in self.elements:
            if id(e) in behind:
                e.extra["behind"] = True
        ordered += [e for e in self.elements if id(e) in behind and e.kind in HEADERS]
        ordered += self.reading(
            [e for e in self.elements if id(e) in behind and e.kind not in HEADERS], self.screen)
        for e in ordered:   # each thing's header: the smallest window or menu holding it
            holders = [i for i, h in enumerate(ordered) if h.kind in HEADERS and h is not e and inside(e.box, h.box, 2)]
            e.parent = min(holders, key=lambda i: R.area(ordered[i].box)) + 1 if holders else 0
        self.more = len(sequence) - n
        return ordered, top

    def name_pictures(self) -> None:
        """Each picture's word from her vocabulary, else how it is drawn. 12-14 (field test, greyed guesses): first
        each title-bar spot gains its place in its window's row of pictures (``rank_spots``), by which a greyed
        maximise is not guessed to be the minimise beside it."""
        pictured = [e for e in self.elements if "shape" in e.extra]
        homes: dict = {}
        for e in pictured:
            homes.setdefault(e.extra.pop("home"), []).append(e.extra["spot"])
        for spots in homes.values():
            rank_spots(spots)
        for e in pictured:
            if e.dh and self.vocab is not None:
                found = self.vocab.match(e.dh, e.fp, sd=e.extra.get("sd", 99), shape=e.extra["shape"],
                                         spot=e.extra["spot"])
                if found:
                    e.name, e.guess = found
            # 12-13 (field test): how it is drawn, said when no word names it ("icon ? x-mark")
            if e.kind != "object" and "look" not in e.extra and not self.letter_like(e):
                words = COLOURFUL if self.many_colours(e) else look(e.extra.get("cand"))
                if words:
                    e.extra["look"] = words

    def many_colours(self, e: Element) -> bool:
        """12-14 (field test): a picture drawn in several colours (an app's icon: a blue pencil on a white page) is a
        picture, not a glyph: its ink grid fit "triangle pointing down", and she might look for a dropdown there. Its
        outline's most colourful pixel is unlike both its ink's mean colour and what it lies on; a one-colour mark
        (a red dot, a white x-mark on a blue bar) has that pixel in its ink or in its background."""
        cand = e.extra.get("cand") or {}
        edge = next((g for g in self.edges if (g["x"], g["y"], g["w"], g["h"]) == (cand.get("x"), cand.get("y"),
                                                                                   cand.get("w"), cand.get("h"))), None)
        if edge is None or not cand.get("mc") or R.chroma(edge["cc"]) <= 80:
            return False
        # what it lies on: its plate (a button's face and frame), else the fill around it
        grounds = [c for c in (cand.get("pf"), cand.get("pl")) if c] or [self.around(e.box, None)]
        return R.cdiff(edge["cc"], cand["mc"]) > 150 and all(g is None or R.cdiff(edge["cc"], g) > 150 for g in grounds)

    def letter_like(self, e: Element) -> bool:
        """12-14 (review): a picture standing in a row with one- or two-character texts of its own height is one more
        character OCR did not read (a calendar's "1", a keypad's "7"), not a drawing: it gets no look-words, which
        said "triangle pointing down" of a 7. A window's close mark beside its title, or a tab's beside its name,
        stands by longer words and keeps its words."""
        cand = e.extra.get("cand") or {}
        ink = tuple(cand["mb"]) if cand.get("mb") else e.box
        h = ink[3]
        return any(len(g["text"].replace(" ", "")) <= 2 and 0.75 * h <= g["box"][3] <= 1.33 * h
                   and abs(centre(g["box"])[1] - centre(ink)[1]) <= 0.35 * h and not R.meet(g["box"], ink)
                   and R.gap(g["box"], ink) <= 20 * h for g in self.groups)

    def content(self, e: Element) -> bool:
        """12-14 (field test, vocabulary): is this labelled row the window's content (a file, a datum) rather than
        its interface? A row with other cells (a size, a time), under a table's headers, or across half its window
        or more (the file list; a sidebar is narrow), or a label that reads as a name of data (digits, a dot, a
        slash: "notes.txt", "2026-12-13")."""
        label = e.extra.get("label")
        point = centre(label) if isinstance(label, tuple) else centre(e.box)
        if e.extra.get("cells") or CONTENT.search(e.text):
            return True
        if any(t.extra.get("header") and holds(t.extra.get("table") or (0, 0, 0, 0), point) for t in self.elements):
            return True
        window = next((w["box"] for w in sorted(self.windows, key=lambda w: R.area(w["box"]))
                       if holds(w["box"], point)), self.screen)
        return bool(e.extra.get("row")) and e.box[2] >= WIDE_ROW * window[2]

    def teach_labels(self) -> None:
        """An icon folded into the label beside it teaches her vocabulary that word (the sidebar's house is
        "home"). 12-14 (field test): only the stable interface teaches (a sidebar, a menu, a toolbar), never a
        list's rows: the folder icon was learned as "desk", a file's name. And a picture that stands beside
        different labels on one screen (the folders "desk", "games" and the sidebar's "world") names nothing: it
        is a kind of thing, not one thing, and is kept apart as mixed."""
        pairs = [(e, e.extra["icon"]) for e in self.elements
                 if isinstance(e.extra.get("icon"), dict) and e.extra["icon"].get("dh") and e.text]
        for e, icon in pairs:
            labels = {f.text.lower() for f, other in pairs if other is icon or alike(icon, other)}
            sd = icon.get("sd", 99)
            if len(labels) > 1:
                self.vocab.mark_mixed(icon["dh"], icon.get("fp"), sd)
            elif not self.content(e):
                self.vocab.saw_label(icon["dh"], icon.get("fp"), e.text, sd=sd, shape=icon.get("shape", ""))

    def behind(self, dialog: Element | None, owners: list[Box]) -> set[int]:
        """12-13 (field test): with a dialog in front, what lies outside it in the window(s) holding it cannot be
        used until it is answered: 15 things behind the quit dialog were numbered as if they could. Those are kept
        out of the numbers (render says them in one line); an open menu is never behind. 12-14 (review): only with
        the capture's focus on the dialog itself (an unknown focus, or a title OCR misread, hides nothing: a click
        on something behind a real dialog does nothing and the change report says so, while one hidden by mistake
        could not be reached at all), and only in the windows holding it: other windows and what lies in no window
        (a panel, the desktop) stay numbered."""
        if dialog is None or "focused" not in dialog.state:
            return set()
        front = [dialog.box] + self.panels
        out = set()
        for e in self.elements:
            if e is dialog or e.kind == "menu":
                continue
            if e.kind == "window":
                if any(R.iou(e.box, o) >= 0.95 for o in owners):
                    out.add(id(e))
            elif any(holds(o, spot(e)) for o in owners) and not any(holds(b, spot(e)) for b in front):
                out.add(id(e))
        return out

    def reading_groups(self, behind: set[int],
                       dialog: Element | None = None) -> list[tuple[Element | None, list[Element]]]:
        """(header, its things in reading order) for: each open menu, the topmost first; then each window, a
        dialog first, then the focused one, then by place; then what lies in no window. 12-13 (field test): a menu
        bar's words landed among a menu's items; one container is read whole before the next."""
        left = [e for e in self.elements if e.kind not in HEADERS and id(e) not in behind]
        groups: list[tuple[Element | None, list[Element]]] = []
        for m in reversed(self.menus):
            mine = [e for e in left if holds(m.box, spot(e))]
            left = [e for e in left if all(e is not x for x in mine)]
            groups.append((m, self.reading(mine, m.box, rules=False)))
        windows = [w["element"] for w in self.windows if id(w["element"]) not in behind]
        windows.sort(key=lambda w: (0 if w is dialog else 1, 0 if "focused" in w.state else 1, w.box[1], w.box[0]))
        home = {}
        for e in left:   # each thing's window: the smallest holding its centre
            c = spot(e)
            home[id(e)] = min((w for w in windows if holds(w.box, c)), key=lambda w: R.area(w.box), default=None)
        for w in windows:
            mine = self.reading([e for e in left if home[id(e)] is w], w.box, away=self.areas)
            # 12-14 (live trial): the field typing goes to is read first in its window, so a dialog's view opens
            # with where her keys go, not with its title bar's pictures and a path bar to click
            first = [e for e in mine if typing_goes(e)]
            groups.append((w, first + [e for e in mine if all(e is not f for f in first)]))
        loose = [e for e in left if home[id(e)] is None]
        groups.append((None, self.reading(loose, self.screen, away=[w.box for w in windows] + self.areas)))
        return groups

    def reading(self, things: list[Element], holder: Box, rules: bool = True, away=()) -> list[Element]:
        """In reading order (order.py); a map's or a board's lines are no panes (``away``: the scene areas)."""
        return reading_order(things, holder, (self.raw.get("rules") or []) if rules else [], self.grid, away)


def build_scene(raw: dict, focus: str = "", vocab=None, scene_id: int = 0, frame=None) -> Scene:
    """One parse of the helper as a scene (see the module's docstring)."""
    raw = mono.apply(raw)   # 12-14 (field test, terminals): monospaced regions read from their cells
    b = _Builder(raw, focus, vocab)
    b.read()
    b.find_selections()   # 12-14 (live trial): before the windows, so a highlight is never a title bar
    b.find_windows()
    b.grid = find_grid(b.flats)   # 12-13 (review): before the controls, so a board's cells are never buttons
    b.find_stacks()
    b.find_toggles()   # 12-14 (review): before the meters, so a slider after a labelled checkbox never takes its label
    b.find_meters()
    b.find_buttons()
    b.find_tabs()
    b.find_menubar()   # 12-13 (field test): before the headers, which took a menu bar over a menu's panel
    b.find_headers()
    b.areas = b.scene_areas()
    b.find_icons()
    b.widen_rows()
    b.find_text()
    b.find_text_areas()
    b.find_still_text_areas()
    if b.areas:
        b.find_scene()
        b.neighbours()
    b.sibling_states()
    elements, top = b.finish()
    return Scene(scene_id, focus, b.W, b.H, elements, reader_lines(raw), b.words, b.grid, top,
                 bool(raw.get("cut")), frame, dict(raw.get("ms") or {}), b.more, raw.get("diff"))
