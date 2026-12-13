"""What an action changed on the screen (M40, 12-13).

``filter_diff`` keeps the boxes of a frame difference that matter: not a 1-3 px sliver, not a text caret or a
terminal's cursor block (solid, at most 8x16), not a learned blinker. ``compare`` matches the things of two scenes
that lie in those boxes and says, in a line of words, what appeared, went, changed state or moved:
``menu appeared: New, New Window, Open... (+11)``, ``window "Save Changes" appeared``, ``"Sound" now on``,
``white triangle moved r5c4 -> r4c4``, or ``nothing changed`` - which is worth as much to her as a change: the
action did nothing, try another way.

12-13: the summary names things by their labels, never by ``#n``: those numbers belong to the scene in between,
and the next view numbers afresh.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from . import rules as R
from .rules import Box, centre, holds, iou, meet
from .scene import HEADERS, Element, Scene

MAX_SUMMARY = 160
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


def _where(e: Element) -> str:
    """Where a thing known only by its look is, for "gone:" and "appeared:". 12-13 (review): an object's text is
    its look ("yellow disc"), so a test of empty text alone never gave one its place, and "gone: yellow disc" did
    not say which of two."""
    if e.at and (not e.text or e.kind in ("object", "region") or e.extra.get("look")):
        return f" ({e.at})"
    return ""


def _label(e: Element) -> str:
    text = e.label()
    return f'"{text}"' if e.text and e.kind not in ("object", "region") else text


def compare(before: Scene | None, after: Scene, boxes: list[Box], shift=None, note: str | None = None) -> Change:
    """``note``: what ``crowded`` said of the difference, said too (its boxes do not hold all of the change)."""
    change = Change()
    if before is None:
        change.nothing = False
        change.summary = "the screen is new"
        return change
    if before.focus != after.focus and after.focus:
        change.window = after.focus
    if not boxes and change.window is None and not shift and not note:
        return change
    old = [e for e in before.elements if _touches(e, boxes)]
    new = [e for e in after.elements if _touches(e, boxes)]
    pairs = match(old, new)
    paired_old = {id(b) for b, _ in pairs}
    paired_new = {id(a) for _, a in pairs}
    appeared = [e for e in new if id(e) not in paired_new]
    gone = [e for e in old if id(e) not in paired_old]
    parts: list[str] = []
    # windows and menus first, with what they brought
    new_windows = [e for e in appeared if e.kind == "window"]
    new_menus = [e for e in appeared if e.kind == "menu"]
    if change.window is not None:
        parts.append(f'window "{change.window}" in front')
    for w in sorted(new_windows, key=lambda e: R.area(e.box)):
        parts.append(f'window "{w.text}" appeared')
    for m in new_menus:
        items = [e for e in appeared if e.kind == "item" and holds(m.box, centre(e.box))]
        names = ", ".join(e.text for e in items[:3])
        more = f" (+{len(items) - 3})" if len(items) > 3 else ""
        parts.append(f"menu appeared: {names}{more}" if items else "menu appeared")
    held = {id(e) for e in appeared if any(holds(h.box, centre(e.box)) for h in new_windows + new_menus)}
    if any(e.kind == "menu" for e in gone):
        parts.append("menu closed")
    for w in [e for e in gone if e.kind == "window"]:
        parts.append(f'window "{w.text}" gone')
    # what a closed menu or window held went with it; what a new one covers is hidden, not gone
    gone_held = {id(e) for e in gone if any(holds(h.box, centre(e.box)) for h in gone + new_windows + new_menus
                                            if h.kind in HEADERS)}
    # states and texts
    for b, a in pairs:
        if a.kind in HEADERS:
            if a.kind == "window" and squash(a.text) != squash(b.text):
                parts.append(f'window now "{a.text}"')
            continue
        added = [s for s in a.state if s not in b.state]
        lost = [s for s in b.state if s not in a.state]
        if squash(a.text) != squash(b.text) and a.text and b.text:
            change.changed.append(a.id)
            parts.append(f'"{b.text}" now reads "{a.text}"')
        elif added or lost:
            change.changed.append(a.id)
            words = [f"now {', '.join(added)}"] if added else []
            words += [f"no longer {', '.join(lost)}"] if lost else []
            parts.append(f"{_label(a)} {' and '.join(words)}")
        if math.dist(centre(a.box), centre(b.box)) > 4 and a.kind not in ("item", "text"):
            change.moved.append(a.id)
            parts.append(f"{_label(a)} moved {_place(b)} -> {_place(a)}")
    change.appeared = [e.id for e in appeared if e.id > 0]
    change.gone = [e.label() for e in gone if e.kind not in HEADERS and id(e) not in gone_held]
    uncovered = [h for h in gone if h.kind in ("menu", "window")]   # what a closed menu hid shows again
    loose_new = [e for e in appeared if e.kind not in HEADERS and id(e) not in held
                 and not any(holds(h.box, centre(e.box)) for h in uncovered)]
    loose_gone = [e for e in gone if e.kind not in HEADERS and id(e) not in gone_held]
    if loose_gone:
        parts.append("gone: " + ", ".join(_label(e) + _where(e) for e in loose_gone[:3])
                     + (f" (+{len(loose_gone) - 3})" if len(loose_gone) > 3 else ""))
    if loose_new:
        parts.append("appeared: " + ", ".join(_label(e) + _where(e) for e in loose_new[:3])
                     + (f" (+{len(loose_new) - 3})" if len(loose_new) > 3 else ""))
    if shift and any(shift):
        dx, dy = shift
        change.scroll = [dx, dy]
        way = ("down" if dy < 0 else "up") if abs(dy) >= abs(dx) else ("right" if dx < 0 else "left")
        parts.append(f"scrolled {way} {max(abs(dx), abs(dy))}px")
    explained = [e.box for e in appeared + gone] + [a.box for b, a in pairs if a.id in change.changed + change.moved]
    for b in boxes:
        if not any(meet(b, e) for e in explained):
            word = R.zone(b, (0, 0, after.w, after.h))
            if word not in change.pixels:
                change.pixels.append(word)
    if note:
        parts.append(note)
    if not parts and change.pixels:
        parts.append("something changed at " + " and ".join(change.pixels[:2]))
    change.nothing = not parts
    change.summary = cut("; ".join(parts)) if parts else "nothing changed"
    return change


def cut(text: str, limit: int = MAX_SUMMARY) -> str:
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."
