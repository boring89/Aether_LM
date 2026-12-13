"""What an action changed on the screen (M40, 12-13).

``filter_diff`` keeps the boxes of a frame difference that matter: not a 1-3 px sliver, not a text caret or a
terminal's cursor block (solid, at most 8x16), not a learned blinker. ``compare`` matches the things of two scenes
that lie in those boxes and says, in a line of words, what appeared, went, changed state or moved:
``new menu "File": New, New Window, Open... (+11)``, ``new window "Save Changes": buttons ...``, ``"Sound" now on``,
``white triangle moved r5c4 -> r4c4``, or ``nothing changed`` - which is worth as much to her as a change: the
action did nothing, try another way.

12-13: the summary names things by their labels, never by ``#n``: those numbers belong to the scene in between,
and the next view numbers afresh.

12-13 (field test): every clause must be TRUE, since she acts on it. A scroll is said only when the helper found
the moved content again (``held``); a recolour is "colours changed", a large change nothing explains "most of
the screen changed"; what a new menu or window lies over is covered, never gone (text half under a menu too:
"apple" is "lapple 12" cut short); each window is said once; a closed menu is named; and a new window's clause
spends the line on what it holds (``new window "Save As": field "Name:" (focused, empty); buttons "Cancel",
"Save" (disabled)``), since a done line keeps only its first 120 characters.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher

from . import rules as R
from .order import band
from .order import rows as order_rows
from .rules import Box, centre, holds, iou, meet
from .scene import HEADERS, Element, Scene

MAX_SUMMARY = 160
MAX_CONTENTS = 72     # a new window's clause: what it holds, in at most this many characters
MAX_QUOTE = 40
MAX_EDIT = 90         # a text area's new text, said in at most this many characters (12-14, live trial)
SHIFT_HELD = 0.5      # eyes.swift's SHIFT_HELD: a shift is a scroll only when this share of the changed edges held
SAME_EDGES = 0.7      # this share of the changed area's edges where they were: the colours changed, not the things
MOST = 0.25           # this share of the frame changed: "most of the screen" when nothing else explains it
CROWDED = 64          # eyes.swift sends at most this many boxes of a difference, the largest first
BLINKER_SIDE = 24
BLINKER_LIFE = 600.0
MAX_BLINKERS = 8


@dataclass
class Change:
    nothing: bool = True
    window: str | None = None
    appeared: list[int] = field(default_factory=list)
    gone: list[str] = field(default_factory=list)
    changed: list[int] = field(default_factory=list)
    moved: list[int] = field(default_factory=list)
    scroll: list[int] | None = None
    pixels: list[str] = field(default_factory=list)
    summary: str = "nothing changed"

    def as_dict(self) -> dict:
        return {"summary": self.summary, "nothing": self.nothing, "appeared": list(self.appeared),
                "gone": list(self.gone), "changed": list(self.changed)}


# --------------------------------------------------------------------------- the diff

def diff_boxes(diff: dict | None) -> list[tuple[int, int, int, int, int]]:
    return [tuple(int(v) for v in b) for b in (diff or {}).get("boxes") or []]


def filter_diff(diff: dict | None, blinkers=()) -> list[Box]:
    """The boxes of a difference that are a change: not thin, not a cursor block, not over a blinker."""
    kept = []
    for x, y, w, h, px in diff_boxes(diff):
        if w <= 3 or h <= 3:
            continue
        if w <= 8 and h <= 16 and px >= 0.8 * w * h:   # a block cursor or a caret
            continue
        b = (x, y, w, h)
        if any(meet(b, k) for k in blinkers):
            continue
        kept.append(b)
    return kept


def crowded(diff: dict | None) -> str | None:
    """12-13 (review): a difference its boxes cannot tell: the frame changed size (no boxes at all), or all 64 boxes
    were sent, so the smallest changes (a small sprite's) may be the ones left out. Then everything may have
    changed: a stored click point is not trusted, and the report says so rather than "nothing changed"."""
    d = diff or {}
    if d.get("resized"):
        return "the screen changed size"
    if len(d.get("boxes") or []) >= CROWDED:
        return "many small changes"
    return None


class Blinkers:
    """Small things that change on their own (a blinking cursor, a clock's colon): learned while settling, only
    when a box at most 24x24 changed and then changed back (A, B, A) with the window unchanged. 12-13: "differed
    between two polls" alone would learn a slow dialog's region and hide it for good. Forgotten after 10
    minutes and whenever the focus changes; at most 8."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.boxes: list[tuple[Box, float]] = []
        self.focus: str | None = None

    def current(self) -> list[Box]:
        now = self.clock()
        self.boxes = [(b, t) for b, t in self.boxes if now - t < BLINKER_LIFE]
        return [b for b, _ in self.boxes]

    def seen_focus(self, focus: str) -> None:
        if self.focus is not None and focus != self.focus:
            self.boxes = []
        self.focus = focus

    def learn(self, first: list[Box], back: list[Box], same_focus: bool) -> None:
        """``first``: what differed from frame A to B; ``back``: what differed from A to C (C after B). A small box
        that changed from A to B and is unchanged from A to C toggled back."""
        if not same_focus:
            return
        for b in first:
            if b[2] > BLINKER_SIDE or b[3] > BLINKER_SIDE:
                continue
            if any(meet(b, k) for k in back):
                continue
            if not any(iou(b, k) > 0.5 for k, _ in self.boxes):
                self.boxes.append((b, self.clock()))
        self.boxes = self.boxes[-MAX_BLINKERS:]

    def clear(self) -> None:
        self.boxes = []
        self.focus = None


# --------------------------------------------------------------------------- matching two scenes

def squash(text: str) -> str:
    return "".join(text.split()).casefold()


def part_of(a: str, b: str) -> bool:
    """One text is a piece (3 characters or more) of the other: the same text, partly covered or uncovered."""
    a, b = squash(a), squash(b)
    short, long = sorted((a, b), key=len)
    return len(short) >= 3 and short != long and short in long


def hamming(a: str, b: str) -> int:
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        return 64


def _near(a: Element, b: Element) -> bool:
    """Close enough to be the same thing moved: 12-13, a piece moves a cell or two; a coin taken at one end of
    the map and one dropped at the other are two things."""
    (ax, ay), (bx, by) = centre(a.box), centre(b.box)
    return math.hypot(ax - bx, ay - by) <= max(64, 2.5 * max(a.box[2], a.box[3]))


def _touches(e: Element, boxes: list[Box]) -> bool:
    return any(meet(e.box, b) for b in boxes) or any(holds(b, centre(e.box)) for b in boxes)


def match(before: list[Element], after: list[Element]) -> list[tuple[Element, Element]]:
    """Pairs of the same thing in two scenes: same kind and text (never empty text), then the same picture,
    then the same kind on the same place; each nearest first."""
    pairs, left, right = [], list(before), list(after)

    def take(test) -> None:
        for a in list(right):
            options = [b for b in left if test(b, a) and _near(b, a)]
            if options:
                b = min(options, key=lambda b: math.dist(centre(b.box), centre(a.box)))
                pairs.append((b, a))
                left.remove(b)
                right.remove(a)

    take(lambda b, a: b.kind == a.kind and squash(a.text) and squash(b.text) == squash(a.text))
    # 12-13 (field test): a text half under a menu reads short ("apple" for "lapple 12"): the same text, cut
    take(lambda b, a: b.kind == a.kind not in HEADERS and part_of(a.text, b.text) and meet(a.box, b.box) > 0)
    # a window keeps its frame when its title changes (a new tab, a saved file); a menu is the same one only by
    # its title: File's panel where Edit's was is a new menu
    take(lambda b, a: b.kind == a.kind == "window" and iou(a.box, b.box) >= 0.8)
    left = [b for b in left if b.kind not in HEADERS]
    right = [a for a in right if a.kind not in HEADERS]
    take(lambda b, a: b.kind == a.kind and a.dh and b.dh and hamming(a.dh, b.dh) <= 6)
    new_heads = [a for a in after if a.kind in HEADERS and all(a is not x for _, x in pairs)]
    old_heads = [b for b in before if b.kind in HEADERS and all(b is not x for x, _ in pairs)]

    def loose(e: Element, heads) -> bool:
        return not any(holds(h.box, centre(e.box)) for h in heads)

    take(lambda b, a: b.kind == a.kind and iou(a.box, b.box) >= 0.5 and loose(a, new_heads) and loose(b, old_heads))
    return pairs


def _place(e: Element) -> str:
    return e.at or "somewhere"


def _direction(was: Box, now: Box) -> str:
    """Which way a thing moved: "right", "up", "down and left" (a way counts when it is at least half the other)."""
    (x0, y0), (x1, y1) = centre(was), centre(now)
    dx, dy = x1 - x0, y1 - y0
    ways = []
    if abs(dy) >= 0.5 * abs(dx):
        ways.append("down" if dy > 0 else "up")
    if abs(dx) >= 0.5 * abs(dy):
        ways.append("right" if dx > 0 else "left")
    return " and ".join(ways)


def _where(e: Element) -> str:
    """Where a thing known only by its look is, for "gone:" and "appeared:". 12-13 (review): an object's text is
    its look ("yellow disc"), so a test of empty text alone never gave one its place, and "gone: yellow disc" did
    not say which of two."""
    if e.at and (not e.text or e.kind in ("object", "region") or e.extra.get("look")):
        return f" ({e.at})"
    return ""


def _q(text: str, room: int = MAX_QUOTE) -> str:
    """Screen text in her prompt: quoted, its own quotes made single, at most ``room`` characters, cut after a
    whole word when one ends in the second half."""
    text = " ".join(text.split()).replace('"', "'")
    if len(text) > room:
        head = text[:room - 3]
        space = head.rfind(" ")
        text = (head[:space] if space >= room // 2 else head).rstrip() + "..."
    return f'"{text}"'


quote = _q   # 12-14 (review): the drive's done lines quote screen text the same way


def _label(e: Element) -> str:
    text = e.label()
    if not e.text and (e.name or e.guess):   # 12-14: her word for a picture is a name, quoted as in the view
        if e.name:
            return f'{e.kind} {_q(e.name)}'
        look = e.extra.get("look")   # 12-14 (live trial): a guess is said with how it is drawn, as in the view
        return f'{e.kind} {_q(e.guess)}?' + (f" {look}" if look else "")
    return _q(text) if e.text and e.kind not in ("object", "region") else text


def _listed(things: list[Element], room: int = 3) -> str:
    return ", ".join(_label(e) + _where(e) for e in things[:room]) + (f" (+{len(things) - room})"
                                                                      if len(things) > room else "")


def scroll_of(diff: dict | None) -> tuple[list[int], Box] | None:
    """The view's move and the pane that moved, as the helper found it held (eyes.swift's ``bestShift``):
    ``[dx, dy]`` with dy > 0 when content came up from below. 12-13 (field test): a difference with no ``held``
    or ``pane`` (an older helper, whose registration was trusted blindly: "scrolled down 34px" for a dialog)
    claims no scroll."""
    d = diff or {}
    shift, pane = d.get("shift"), d.get("pane")
    if not shift or not any(shift) or not pane or float(d.get("held") or 0) < SHIFT_HELD:
        return None
    return [int(shift[0]), int(shift[1])], tuple(int(v) for v in pane)


def _carried(e: Element, shift: list[int], pane: Box) -> Element:
    """A thing of the frame before, where the scroll put it: so what the pane carried pairs with itself and does
    not "move", and what left the pane is out of view."""
    if not R.inside(e.box, pane, 2) or e.kind in HEADERS:
        return e
    x, y, w, h = e.box
    return replace(e, box=(x - shift[0], y - shift[1], w, h))


def _states(e: Element) -> str:
    return f" ({', '.join(e.state)})" if e.state else ""


def _field(e: Element) -> str:
    if e.extra.get("textarea"):   # 12-13 (field test): where typing goes
        return "text area"
    value = e.extra.get("value")
    return f"field {_q(e.text)}" + (f" holding {_q(value, 24)}" if value and value != e.text else "") + _states(e)


def contents(window: Element, things: list[Element], room: int = MAX_CONTENTS) -> str:
    """What a new window holds, in a few words: its fields (the focused one first), its buttons (the bottom row
    first: a dialog's answers), its toggles, its message (the first text of three words or more, in the room
    left), its items; each group once with its kind's word; what has no room is left to the next view. 12-13
    (field test): "window "Save As" appeared" said nothing of what she could do there, and a done line keeps
    120 characters: ``new window "Save As": field "Name:" (focused, empty); buttons "Cancel", "Save" (disabled)``
    is 89."""
    held = [e for e in things if e.kind not in HEADERS and holds(window.box, centre(e.box))]
    fields = sorted((e for e in held if e.kind == "field"), key=lambda e: ("focused" not in e.state, e.box[1]))
    buttons = sorted((e for e in held if e.kind == "button" and e.text),
                     key=lambda e: (-((e.box[1] + e.box[3]) // 12), e.box[0]))
    groups = [("", fields, _field), ("buttons ", buttons, lambda e: _q(e.text) + _states(e)),
              ("toggles ", [e for e in held if e.kind == "toggle"], lambda e: _q(e.text) + _states(e)),
              ("", [e for e in held if e.kind == "text" and len(e.text.split()) >= 3][:1], None),
              ("items ", [e for e in held if e.kind in ("item", "tab") and "menu" not in e.state],
               lambda e: _q(e.text) + _states(e))]
    said, used = [], 0
    for head, group, say in groups:
        words = []
        for e in group:
            bit = say(e) if say else _q(e.text, max(16, room - used - 6))
            piece = (head if not words else "") + bit
            if used + len(piece) + 2 > room:
                continue
            words.append(piece)
            used += len(piece) + 2
        if words:
            said.append(", ".join(words))
    return "; ".join(said)


def _level(b: Element, a: Element) -> str:
    """12-13 (field test): a slider's or a bar's new level ("70%"), a scrollbar's new place; "" when the same."""
    if a.extra.get("level") is not None and a.extra.get("level") != b.extra.get("level"):
        return f"{a.extra['level']}%"
    if a.extra.get("where") and a.extra.get("where") != b.extra.get("where"):
        return a.extra["where"]
    return ""


def _seen(title: str, known) -> bool:
    """Was a window of this title in front before (``known``: the squashed focus titles seen; None: not kept)?"""
    if known is None:
        return True
    t = squash(title)
    return len(t) >= 3 and any(k and (k == t or k in t or t in k) for k in known)


def _bare(text: str) -> str:
    """A line's text without a caret OCR read into its ends ("yogurt|", "|hazel")."""
    return text.strip().strip("|").strip()


def _area_lines(scene: Scene, area: Box) -> list[Element]:
    """The lines of text in a text area, in reading order (rows by overlap, each left to right)."""
    things = [e for e in scene.elements if e.kind in ("text", "item") and holds(area, centre(e.box))
              and not e.extra.get("behind")]
    return [u[2] for row in order_rows([(band(e), e.box[0], e) for e in things]) for u in row]


def _alnum(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _home(scene: Scene, area: Box) -> tuple[str | None, bool]:
    """The title of the window holding a text area (None in no window), and whether a menu or another window lies
    over it (then its lines are covered or uncovered, not edited)."""
    holding = [e for e in scene.elements if e.kind == "window" and R.inside(area, e.box, 4)]
    home = min(holding, key=lambda e: R.area(e.box), default=None)
    over = any(e.kind in ("menu", "window") and e is not home and all(e is not h for h in holding)
               and meet(e.box, area) for e in scene.elements)
    return (home.text if home is not None else None), over


def _q_tail(text: str, room: int = MAX_QUOTE) -> str:
    """``_q`` keeping the end of a long text rather than its start (a terminal's newest lines), cut before a whole
    word when one starts in the first half."""
    text = " ".join(text.split()).replace('"', "'")
    if len(text) > room:
        tail = text[len(text) - (room - 3):]
        space = tail.find(" ")
        text = "..." + (tail[space + 1:] if 0 <= space < room // 2 else tail).lstrip()
    return f'"{text}"'


def _scrolled(old: list[str], new: list[str]) -> list[str] | None:
    """12-14 (review): the lines a full terminal added as it scrolled, or None. Its screen full, a command and its
    output push lines off its top, so neither end of the text stays and it read `text now: "line 2 output / ..."`
    (its old scrollback, cut at 90 characters) for `$ echo hello`. Found as the smallest ``s`` for which the old
    lines after the first ``s`` (two or more of them, its last, the prompt, aside) begin the new text, and the old
    prompt begins the line in its place (the prompt with the command typed after it); then what follows it came."""
    for s in range(1, len(old)):
        n = len(old) - s   # the old lines still in view, its prompt last
        if n - 1 < 2:
            return None
        if n > len(new) or old[s:-1] != new[:n - 1] or not new[n - 1].startswith(old[-1]):
            continue
        came = new[n - 1:] if new[n - 1] != old[-1] else new[n:]
        return came or None
    return None


def text_edits(before: Scene, after: Scene, boxes: list[Box]) -> tuple[list[str], set[int], list[Box], list[int]]:
    """12-14 (live trial): what typing did to a text area's text, as one clause per area. Its lines were paired one
    by one, nearest first, so sorted lines read `"hazel" now reads "[nectarl"` (two different lines), a caret read
    into a line was a change (`"|hazel" now reads "hazel"`), and the 160 characters ran out before the text did;
    reordered lines, each still somewhere, were no change at all. Now the area's lines are compared in order, carets
    taken off: one line replaced is `"a" now reads "b"`; lines only added (a terminal's output) `text added: "..."`;
    only taken away `text removed: "..."`; else `text now: "hazel / nectar / ..."`, cut at its end. With the text the
    same, a new selection is `all text selected` (or what is), and a caret moved `typing now goes: ...`. 12-14
    (review): lines a full terminal scrolled off its top are no rewrite (``_scrolled``), and where typing goes on the
    last line a long quote keeps its end. Returns (clauses, ids of the things they speak for, the areas, the areas'
    numbers). Only for one document: the area's window keeps its title but for marks (a "*" for unsaved), and no
    menu or other window lies over it (a new tab's empty page, or a menu's items, are not her edits)."""
    clauses: list[str] = []
    spoken: set[int] = set()
    areas: list[Box] = []
    numbers: list[int] = []
    olds = [e for e in before.elements if e.extra.get("textarea") and not e.extra.get("behind")]
    news = [e for e in after.elements if e.extra.get("textarea") and not e.extra.get("behind")]

    def bare(box: Box) -> Element:   # no text area there: as if one with no selection and no caret were
        return Element("field", "", (), box, extra={"textarea": True})

    # 12-14 (review): a selection hides the caret, and an area with neither is found only when it looks like a text
    # view, so select-all or deselect can make the area come or go: with no counterpart it was never said, and its
    # box explained the highlight away ("nothing changed"). Paired then with no area, as if that one had no
    # selection; an area that comes or goes with only its caret (a blink) stays unsaid.
    couples = []
    for a in news:
        b = max(olds, key=lambda o: iou(o.box, a.box), default=None)
        if b is None or iou(b.box, a.box) < 0.5:
            if not a.extra.get("selected"):
                continue
            b = bare(a.box)
        couples.append((b, a))
    for b in olds:
        if b.extra.get("selected") and not any(iou(b.box, a.box) >= 0.5 for a in news):
            couples.append((b, bare(b.box)))
    for b, a in couples:
        if not any(meet(a.box, x) for x in boxes):
            continue
        (was_home, was_over), (now_home, now_over) = _home(before, b.box), _home(after, a.box)
        if was_over or now_over or (was_home is None) != (now_home is None) \
                or _alnum(was_home or "") != _alnum(now_home or ""):
            continue
        was, now = _area_lines(before, b.box), _area_lines(after, a.box)
        spoken |= {id(e) for e in was + now + [a, b]}
        old, new = [_bare(e.text) for e in was], [_bare(e.text) for e in now]
        old, new = [t for t in old if t], [t for t in new if t]
        clause = ""
        # a terminal's newest text is at its end, where it types: a long quote keeps its end there
        say = _q_tail if str(a.extra.get("typing") or "").startswith("last line") else _q
        if old != new:
            head = 0
            while head < min(len(old), len(new)) and old[head] == new[head]:
                head += 1
            tail = 0
            while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
                tail += 1
            gone, came = old[head:len(old) - tail], new[head:len(new) - tail]
            rolled = _scrolled(old, new) if gone and came and not (len(gone) == 1 and len(came) == 1) else None
            if len(gone) == 1 and len(came) == 1:
                clause = f"{_q(gone[0])} now reads {_q(came[0])}"
            elif rolled:
                clause = "text added: " + _q_tail(" / ".join(rolled), MAX_EDIT)
            elif came and not gone:
                clause = "text added: " + say(" / ".join(came), MAX_EDIT)
            elif gone and not came:
                clause = "text removed: " + say(" / ".join(gone), MAX_EDIT)
            else:
                clause = ("text now: " + say(" / ".join(new), MAX_EDIT)) if new else "text area now empty"
        else:
            chosen, had = a.extra.get("selected", ""), b.extra.get("selected", "")
            if chosen and chosen != had:
                clause = "all text selected" if chosen == "all" else f"text selected: {_q(chosen)}"
            elif had and not chosen:
                clause = "text no longer selected"
            elif a.extra.get("typing") and b.extra.get("typing") and a.extra["typing"] != b.extra["typing"]:
                clause = f"typing now goes: {a.extra['typing']}"   # the text the same, the caret elsewhere
        if clause:
            clauses.append(clause)
            areas.append(a.box)
            if a.id > 0:
                numbers.append(a.id)
    return clauses, spoken, areas, numbers


def _typed_key(typed: str | None) -> str:
    """The last line of typed text with a letter or digit in it, as letters and digits: what to look for."""
    lines = [line for line in (typed or "").split("\n") if _alnum(line)]
    return _alnum(lines[-1]) if lines else ""


def _holds_typed(text: str, key: str) -> bool:
    """Does a field's text hold what was typed? OCR may misread a letter or two ("/sv/world" for "/srv/world"):
    a key of five or more characters counts when 85% of it is found in order within a span of the text two longer
    than it. 12-14 (review): found anywhere in order, the letters of "hello" were in "the world below" and those of
    "sword" in "/srv/world/desk/games", so a path field the app refilled was "typed into"."""
    have = _alnum(text)
    if len(key) < 2 or not have:
        return False
    if key in have:
        return True
    if len(key) < 5:
        return False
    span = len(key) + 2
    found = max(sum(m.size for m in SequenceMatcher(None, key, have[i:i + span], autojunk=False).get_matching_blocks())
                for i in range(max(1, len(have) - len(key) + 1)))
    return found >= 0.85 * len(key)


def _value(e: Element) -> str:
    return e.extra.get("value") or ""


def _labelled(e: Element) -> bool:
    """A field with a label beside it (its text is the label, its value apart), not a text area."""
    return e.kind == "field" and not e.extra.get("textarea") and bool(e.text) and e.text != _value(e)


def typed_into(pairs: list[tuple[Element, Element]], appeared: list[Element], typed: str | None) -> Element | None:
    """12-14 (live trial): the one field a TYPE went into: it holds the typed text's last line now and did not
    before (a changed field, or a new one: a search box that opens on the first key). In the trial her path went
    into a search box she had opened by a click, and the report said only `gone: ...; appeared: ...`. A text
    area's own clause (``text_edits``) says what typing did there; none found, nothing is claimed."""
    key = _typed_key(typed)
    if len(key) < 2:
        return None
    was = {id(a): b for b, a in pairs}
    found = []
    for a in [a for _, a in pairs] + appeared:
        if a.kind != "field" or a.extra.get("textarea") or a.extra.get("behind") or not _holds_typed(_value(a), key):
            continue
        b = was.get(id(a))
        if b is not None and _holds_typed(_value(b), key):
            continue
        found.append(a)
    return found[0] if len(found) == 1 else None


def _typed_clause(e: Element, new: bool) -> str:
    """``typed into field "Name:", now "/srv/world/desk/eagle-328.txt"``: short, since a done line keeps 120
    characters and the TYPE itself is said before it."""
    where = f"field {_q(e.text)}" if _labelled(e) else ("a new field" if new else "a field")
    return f"typed into {where}, now {_q(_value(e), MAX_EDIT)}"


def compare(before: Scene | None, after: Scene, boxes: list[Box], diff: dict | None = None,
            note: str | None = None, known=None, typed: str | None = None) -> Change:
    """``diff``: the helper's difference (its verified shift, ``same``, ``frac``); ``note``: what ``crowded``
    said of it, said too (its boxes do not hold all of the change); ``known``: the window titles (squashed) that
    were in front before this action, so a window that comes into view where one closed is told from a new one;
    ``typed``: the text a TYPE typed, so the report says which field it went into (12-14, live trial)."""
    change = Change()
    if before is None:
        change.nothing = False
        change.summary = "the screen is new"
        return change
    scrolled = scroll_of(diff)
    shift, pane = scrolled if scrolled else (None, None)
    if before.focus != after.focus and after.focus:
        change.window = after.focus
    if not boxes and change.window is None and not shift and not note:
        return change
    old = [e for e in before.elements if _touches(e, boxes)]
    if shift:
        old = [_carried(e, shift, pane) for e in old]
    new = [e for e in after.elements if _touches(e, boxes)]
    pairs = match(old, new)
    paired_old = {id(b) for b, _ in pairs}
    paired_new = {id(a) for _, a in pairs}
    appeared = [e for e in new if id(e) not in paired_new]
    gone = [e for e in old if id(e) not in paired_old]
    new_heads = [e for e in appeared if e.kind in ("window", "menu")]
    old_heads = [e for e in gone if e.kind in ("window", "menu")]
    # a window wholly under a window or menu that closed is back in view; the other new ones lie over things.
    # 12-14 (review): the pixels cannot tell a window uncovered from a new one opened where the other was (a
    # smaller "Confirm" as "Preferences" closes): back only with a title seen in front before
    back = [w for w in new_heads if w.kind == "window" and any(R.inside(w.box, g.box, 8) for g in old_heads)
            and _seen(w.text, known)]
    over = [h for h in new_heads if all(h is not w for w in back)]
    parts: list[str] = []
    said: set[str] = set()   # windows already named: each once (12-13, field test)
    target = typed_into(pairs, appeared, typed)
    if target is not None:   # first: where her keys went is what she needs to know of a TYPE
        parts.append(_typed_clause(target, id(target) not in paired_new))

    def window_clause(w: Element, verb: str, new: bool = False) -> None:
        said.add(squash(w.text))
        parts.append(f"new window {_q(w.text, 60)}{verb}" if new else f"window {_q(w.text, 60)} {verb}")

    # windows first (the topmost, smallest, first), then menus, each with what it holds
    for w in sorted((e for e in appeared if e.kind == "window" and all(e is not x for x in back)),
                    key=lambda e: R.area(e.box)):
        inside = contents(w, appeared)
        window_clause(w, f": {inside}" if inside else "", new=True)
    for m in (e for e in appeared if e.kind == "menu"):
        items = [e for e in appeared if e.kind == "item" and holds(m.box, centre(e.box))]
        name = f"new menu {_q(m.text)}" if m.text else "new menu"
        parts.append(f"{name}: {', '.join(_q(e.text, 30)[1:-1] for e in items[:3])}"
                     + (f" (+{len(items) - 3})" if len(items) > 3 else "") if items else name)
    for m in (e for e in gone if e.kind == "menu"):
        parts.append(f"menu {_q(m.text)} closed" if m.text else "menu closed")
    # a window a new one lies over is covered, not gone (12-13, field test: the window under Save As); 12-14
    # (review): over its title bar, since a window whose bar is gone from view went (a smaller dialog opened
    # where a closed one was lies over its old box, not over its bar)
    for w in (e for e in gone if e.kind == "window"):
        bar = w.extra.get("bar") or w.box
        if not any(meet(bar, n.box) for n in over) and squash(w.text) not in said:
            window_clause(w, "gone")
    for w in back:   # 12-14 (review): with what it holds, so either reading tells her what she can press
        inside = contents(w, [e for e in appeared if not e.extra.get("textarea")])
        window_clause(w, ("in front" if squash(w.text) == squash(after.focus or "") else "in view")
                      + (f": {inside}" if inside else ""))
    # 12-14 (live trial): a text area's text, said whole by its own clause before a title's change
    edits, spoken, edited, edited_ids = text_edits(before, after, boxes)
    parts += edits
    # what a closed menu or window held went with it; what a new one lies over, even in part, is covered
    gone_held = {id(e) for e in gone if any(holds(h.box, centre(e.box)) for h in old_heads)}
    covered = {id(e) for e in gone if any(meet(e.box, h.box) for h in over)}
    held = {id(e) for e in appeared if any(holds(h.box, centre(e.box)) for h in new_heads)}
    uncovered = {id(e) for e in appeared if any(meet(e.box, h.box) for h in old_heads)}
    # states and texts
    told: set[int] = set()
    moved: set[int] = set()
    for b, a in pairs:
        if id(a) in spoken or id(b) in spoken or a is target:
            continue
        if a.kind in HEADERS:
            if a.kind == "window" and squash(a.text) != squash(b.text) and squash(a.text) not in said:
                said.add(squash(a.text))
                parts.append(f"window now {_q(a.text, 60)}")
            continue
        # 12-13 (field test): a menu bar's opener is "open" while its menu is: the menu's own clause says so
        added = [s for s in a.state if s not in b.state and s != "open"]
        lost = [s for s in b.state if s not in a.state and s != "open"]
        level = _level(b, a)
        if _labelled(a) and _labelled(b) and squash(a.text) == squash(b.text) and _value(a) != _value(b):
            # 12-14 (live trial): a labelled field's new value, said ("Name:" no longer empty told nothing of it)
            told.add(id(a))
            added, lost = [s for s in added if s != "empty"], [s for s in lost if s != "empty"]
            words = [f"now holds {_q(_value(a), MAX_EDIT)}" if _value(a) else "now empty"]
            words += [f"now {', '.join(added)}"] if added else []
            words += [f"no longer {', '.join(lost)}"] if lost else []
            parts.append(f"field {_q(a.text)} {' and '.join(words)}")
        elif squash(a.text) != squash(b.text) and a.text and b.text:
            if part_of(a.text, b.text) and (any(meet(a.box, h.box) for h in over)
                                            or any(meet(b.box, h.box) for h in old_heads)):
                continue   # partly covered by what opened, or uncovered by what closed: the same text
            told.add(id(a))
            parts.append(f"{_q(b.text)} now reads {_q(a.text)}")
        elif added or lost:
            told.add(id(a))
            words = [f"now {', '.join(added)}"] if added else []
            words += [f"no longer {', '.join(lost)}"] if lost else []
            parts.append(f"{_label(a)} {' and '.join(words)}")
        elif level:
            told.add(id(a))
            parts.append(f"{_label(a)} now {level}")
        if shift and R.inside(a.box, pane, 2):
            continue   # in the pane that scrolled: what moves there, the scroll moved
        if (math.dist(centre(a.box), centre(b.box)) > 4 and a.kind not in ("item", "text")
                and not a.extra.get("textarea")):
            moved.add(id(a))
            if _place(b) == _place(a):   # 12-14: a step within one tenth of a map still has a direction
                parts.append(f"{_label(a)} moved {_direction(b.box, a.box)} within {_place(a)}")
            else:
                parts.append(f"{_label(a)} moved {_place(b)} -> {_place(a)}")
    if change.window is not None and squash(change.window) not in said:
        window_clause(Element("window", change.window), "in front")
    # 12-13 (field test): by number only what is numbered (a thing behind a dialog has none); by identity inside
    change.appeared = [e.id for e in appeared if e.id > 0 and not e.extra.get("textarea")]
    change.changed = [a.id for _, a in pairs if (id(a) in told or a is target) and a.id > 0] + edited_ids
    change.moved = [a.id for _, a in pairs if id(a) in moved and a.id > 0]
    # 12-13 (field test): a text area is seen by its caret, which blinks: it is never said to come or go.
    # 12-14 (field test): only what she was shown comes or goes: a thing numbered in the view it was in (a window's
    # picture behind a dialog, unnumbered there and not found in front, "appeared" and "went" with the dialog)
    loose_gone = [e for e in gone if e.kind not in HEADERS and id(e) not in gone_held | covered | spoken
                  and not e.extra.get("textarea") and e.id > 0]
    loose_new = [e for e in appeared if e.kind not in HEADERS and id(e) not in held | uncovered | spoken
                 and not e.extra.get("textarea") and e.id > 0 and e is not target]
    change.gone = [e.label() for e in loose_gone]
    if shift:
        dx, dy = shift
        change.scroll = [dx, dy]
        way = ("down" if dy > 0 else "up") if abs(dy) >= abs(dx) else ("right" if dx > 0 else "left")
        at = "" if R.area(pane) >= 0.5 * after.w * after.h else f" at {R.zone(pane, (0, 0, after.w, after.h))}"
        parts.append(f"scrolled {way} {max(abs(dx), abs(dy))}px{at}")
        if loose_new:
            parts.append("into view: " + _listed(loose_new))
        if loose_gone:
            parts.append("out of view: " + _listed(loose_gone))
    else:
        if loose_gone:
            parts.append("gone: " + _listed(loose_gone))
        if loose_new:
            parts.append("appeared: " + _listed(loose_new))
    # 12-14 (review): a text area that came or went explains the pixels in it only when its clause was said (a
    # selection's highlight was explained away by its box, and select-all read "nothing changed")
    explained = ([e.box for e in appeared + gone if not e.extra.get("textarea")]
                 + [a.box for b, a in pairs if id(a) in told | moved] + edited
                 + ([target.box] if target is not None else []))
    for b in boxes:
        if not any(meet(b, e) for e in explained):
            word = R.zone(b, (0, 0, after.w, after.h))
            if word not in change.pixels:
                change.pixels.append(word)
    d = diff or {}
    recolour = float(d.get("same") or 0) >= SAME_EDGES
    if not shift and not new_heads and not old_heads and float(d.get("frac") or 0) > MOST:
        parts.append("colours changed" if recolour else "most of the screen changed")
    elif not parts and change.pixels:
        parts.append(("colours changed at " if recolour else "something changed at ")
                     + " and ".join(change.pixels[:2]))
    if note:
        parts.append(note)
    change.nothing = not parts
    change.summary = cut("; ".join(parts)) if parts else "nothing changed"
    return change


def cut(text: str, limit: int = MAX_SUMMARY) -> str:
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."
