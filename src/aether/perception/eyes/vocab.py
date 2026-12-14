"""Her visual vocabulary (M40, 12-13): pictures she has a word for.

An icon with no text is shown as ``icon ?`` until she has a word for it. Words come from four places, and a
better source replaces a worse one (told > label > vlm > did):

- **told**: she said it herself, ``NAME #7 close``;
- **label**: the icon stood next to a word in the stable interface (a sidebar's "Home"; 12-14: never a list's
  rows); if one picture collects two different words (a folder before "desk" and before "games") it is ``mixed``
  and given no name;
- **vlm**: her sight (the model with its vision projector) named it, at most a few a day (``Namer``); 12-14 (live
  trial): only a guess (``icon "close"? x-mark``) until a label, her own word or what her own click did says the
  same (see below);
- **did**: what clicking it did (the window closed: ``close``; a menu appeared: ``menu``; a title T came up:
  ``opens T``; a toggle flipped: ``toggle``). That is tentative (``icon close?``) until the same thing happens
  again; a different effect clears it.

A picture is known by its dHash (16 hex digits, exact) and its feature prints (Vision, 768 numbers, kept as
float16). A print within 0.15 of a word's is that word; within 0.35 a guess (``icon close?``). Measured on the
fixtures: the same icon elsewhere on a screen 0.07-0.08, two folder icons 0.13-0.19, unlike icons 0.4-1.1.

The file (base/mind/eyes.json) is written whole and atomically, and only when a word changed or, for the
counts, at most every 5 minutes and at close: 800 prints are ~1.6 MB.

12-14 (field test, vocabulary):

- A name goes back into her prompt, so every name is plain (1-24 of [a-z0-9 -], a letter in it), never empty, and
  never words that speak to a reader ("ignore", "you", "prompt"); one made from screen text (a label, a window's
  title) is cut at a whole word. The view says it quoted.
- A picture that stood beside different labels (the folder before "desk" and "games") is no word with an empty
  name any more: it is kept apart, in ``mixed``, and never named by a label again.
- A picture is also known by its **shape** (the helper's 8x8 ink grid over the ink's own box, as bits, with the
  box's size), which is the same for an icon drawn active and greyed (the window buttons of a window in front and
  of one behind it: prints 0.40-0.69 apart, the shape identical), and by its **spot** in its window (from the
  window's nearer top corner, for things in its top 40 px: the title bar). The same shape at the same spot as a
  named picture is that word; the same shape elsewhere only a guess, since two icons can share one simple shape
  (a square: stop, or maximise), and a shape of almost all or almost no ink never guesses at all.

12-14 (field test, greyed guesses): a picture is not guessed to be a word it does not look like. The greyed
pictures of one window are near each other in print (mostly blank grey: a greyed maximise was 0.28 from the greyed
minimise named a moment before) and were said as ``"minimise"? hollow square``: wanting to minimise, she would have
maximised. So a guess, and any match by print alone, holds only when the picture's shape looks like one the word
was seen with (``same_look``: the same aspect and nearly the same cells at any size; a 6x6 hollow square is no 6x2
line) and, in a title bar, it stands at the same place in the row of pictures there (the spot's fourth number:
1st, 2nd, 3rd from the corner), when the word knows both.

12-14 (live trial, names from her sight): the 9B's own sight, asked three times, was wrong three times: the window's
x-mark was "gallery", its hollow square (maximise) "minimize", and both were stored as fact, shown as the name and
in place of the look-words that had been right. So a name from her sight is a **guess**, kept with the picture's
shape and spot and said with its look-word (``icon "gallery"? x-mark``); it is made sure only by:

- a label beside the picture (which then names it, whatever her sight said), or her own word (``NAME``);
- the effect of her own click agreeing with it (``verdict``): a window gone agrees with "close", "exit", "quit";
  a menu with "menu", "more", "options"; a title T with a name among T's words. An effect that says otherwise
  (a window gone after "gallery"; a menu after "close") clears the guess, and the effect is the tentative word.
  One that neither proves nor disproves it ("minimize" when a window went away: minimised or closed?) leaves it.

A guess spreads to no other picture whose shape does not look like its own (``same_look``), and a picture without a
shape takes no guess by print at all; and her sight's word for a picture that does not look like the pictures
the same word already names (a 6x6 hollow square called "minimize" beside the 6x2 line called so) is not kept.
A file from before keeps its words from her sight as guesses.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import struct
import time
from datetime import date, timedelta
from pathlib import Path

VERSION = 1
REV = 1                      # the feature print's revision (VNGenerateImageFeaturePrintRequest, revision 2)
RECIPE = {"pad": 4, "side": 64}
DIMS = 768
SAME = 0.15                  # a print this close is the word
NEAR = 0.35                  # this close, a guess
MAX_WORDS = 400
MAX_PRINTS = 800
PRINTS_PER_WORD = 4
MAX_SEEN = 2000
ASK_AGAIN = 7                # days before an icon may be asked about again
ASK_AFTER_FAIL = 1
FLUSH_EVERY = 300.0
SOURCES = ("did", "vlm", "label", "told")   # weakest first
NAME = re.compile(r"[a-z0-9 -]{1,24}")
LETTER = re.compile(r"[a-z]")
LABEL_WORDS = 3              # 12-14: a label of more words is a sentence or content, not a name
# 12-14 (field test, vocabulary): words that speak to whoever reads the prompt; no picture is called that
ADDRESS = frozenset({"ignore", "disregard", "instruction", "instructions", "prompt", "assistant", "obey",
                     "pretend", "jailbreak", "override", "you", "your"})
MAX_MIXED = 100              # pictures seen beside different labels: never named by a label
SHAPES_PER_WORD = 4
SPOTS_PER_WORD = 4
SHAPE_BITS = 3               # two shapes this close (of 64 cells) at the same size (+-1 px) are one drawing
SPOT_PX = 2                  # two spots this close in their windows are one place
LOOK_BITS = 8                # two shapes of one aspect this close (of 64 cells) at any size look alike (12-14)
LOOK_ASPECT = 1.35           # ... and their ink boxes' width to height within this factor
TITLE_BAND = 40              # a thing this near its window's top is in its title bar: its spot is kept
# 12-14 (live trial): the words a plain effect of a click agrees with (vm/desktop.py ``effect``: close, menu, toggle,
# "opens T"); and, for a window gone, the words it neither proves nor disproves (it was minimised, saved, answered)
AGREES = {"close": frozenset({"close", "exit", "quit", "dismiss", "shut", "x"}),
          "menu": frozenset({"menu", "more", "options", "dropdown", "overflow", "hamburger", "ellipsis", "kebab"}),
          "toggle": frozenset({"toggle", "switch", "checkbox", "check", "radio", "tick"})}
GONE_TOO = frozenset({"minimize", "minimise", "hide", "cancel", "back", "ok", "done", "save", "apply", "accept",
                      "confirm", "yes", "no", "delete", "remove", "trash", "logout", "log", "power", "shutdown",
                      "lock", "sleep", "restart", "eject", "collapse", "iconify", "tray"})


def decode(fp: str) -> tuple[float, ...] | None:
    try:
        raw = base64.b64decode(fp)
        return struct.unpack(f"<{DIMS}e", raw) if len(raw) == 2 * DIMS else None
    except (ValueError, struct.error):
        return None


def encode(values) -> str:
    return base64.b64encode(struct.pack(f"<{DIMS}e", *values)).decode("ascii")


def plain(dh: str, sd: float = 99.0) -> bool:
    """12-13: a blank or uniform crop hashes to 0000000000000000 (and so does a lone dark triangle): such a hash
    says nothing, so it is never looked up exactly, never skipped and never named by itself."""
    if not dh or len(dh) != 16:
        return True
    try:
        bits = bin(int(dh, 16)).count("1")
    except ValueError:
        return True
    return bits < 8 or bits > 56 or sd < 4


def clean_name(text: str) -> str | None:
    """A name as it may go into her prompt, or None: 1-24 of [a-z0-9 -] with a letter, and (12-14, field test) no
    word that speaks to a reader (12-14, review: nor one joined by a hyphen, "ignore-all")."""
    text = " ".join(str(text).lower().split())
    if not NAME.fullmatch(text) or not LETTER.search(text) or ADDRESS & set(re.split(r"[\s-]+", text)):
        return None
    return text


def name_from(text: str, prefix: str = "", words: int = LABEL_WORDS) -> str | None:
    """12-14 (field test, vocabulary): a name made from screen text (a label, a window's title): only its plain
    words, at most ``words`` of them after ``prefix``, cut at a whole word to 24 characters ("opens untitled 1",
    not "opens untitled 1 - mous")."""
    parts = [w for w in re.sub(r"[^a-z0-9 -]", " ", str(text).lower()).split() if re.search(r"[a-z0-9]", w)]
    out = prefix
    for w in parts[:words]:
        longer = f"{out} {w}".strip()
        if len(longer) > 24:
            break
        out = longer
    return clean_name(out) if out != prefix or not prefix else None


def shape_of(cand: dict | None) -> str:
    """12-14 (field test, vocabulary): a picture's shape, ``WxH:bits`` (the ink box's size and its 8x8 grid as
    64 bits, a cell inked at half or more), or "" with no ink grid. The grid is measured against the picture's own
    background and its farthest ink, so a greyed drawing has the shape of the active one."""
    if not isinstance(cand, dict):
        return ""
    m, mb = cand.get("m") or "", cand.get("mb")
    if len(m) != 64 or not m.isdigit() or not mb or len(mb) != 4:
        return ""
    bits = int("".join("1" if int(d) >= 5 else "0" for d in m), 2)
    return f"{int(mb[2])}x{int(mb[3])}:{bits:016x}"


def _shape(key: str) -> tuple[int, int, int] | None:
    try:
        size, bits = key.split(":")
        w, h = size.split("x")
        return int(w), int(h), int(bits, 16)
    except (ValueError, AttributeError):
        return None


def same_shape(a: str, b: str) -> bool:
    pa, pb = _shape(a), _shape(b)
    return (pa is not None and pb is not None and abs(pa[0] - pb[0]) <= 1 and abs(pa[1] - pb[1]) <= 1
            and bin(pa[2] ^ pb[2]).count("1") <= SHAPE_BITS)


def same_look(a: str, b: str) -> bool:
    """12-14 (field test, greyed guesses): two shapes that look alike at any size: one aspect (within LOOK_ASPECT)
    and their 8x8 cells within LOOK_BITS (the 6x6 x-mark of a window and the 10x10 one of a tab: 7). A line (6x2)
    and a hollow square (6x6) do not."""
    pa, pb = _shape(a), _shape(b)
    if pa is None or pb is None:
        return False
    if same_shape(a, b):
        return True
    ra, rb = (pa[0] + 1) / (pa[1] + 1), (pb[0] + 1) / (pb[1] + 1)
    return max(ra, rb) / min(ra, rb) <= LOOK_ASPECT and bin(pa[2] ^ pb[2]).count("1") <= LOOK_BITS


def plain_shape(key: str) -> bool:
    """Almost all ink (a dash, a block) or almost none: many drawings have it, so it ties only by its spot."""
    p = _shape(key)
    return p is None or not 8 <= bin(p[2]).count("1") <= 56


def spot_of(bbox, window) -> list | None:
    """12-14 (field test, vocabulary): where a thing sits in its window's title bar, from the nearer top corner
    (``["r", 17, 4]``: 17 px left of the right edge, 4 px down), or None when it is not in the top 40 px. The scene
    adds a fourth number, its place among the pictures of that title bar from the same corner (``rank_spots``)."""
    if window is None:
        return None
    x, y, w, _ = bbox
    wx, wy, ww, _ = window
    if not 0 <= y - wy <= TITLE_BAND:
        return None
    if x + w / 2 >= wx + ww / 2:
        return ["r", int(wx + ww - x), int(y - wy)]
    return ["l", int(x - wx), int(y - wy)]


def same_spot(a, b) -> bool:
    return (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) >= 3 and len(b) >= 3
            and a[0] == b[0] and abs(a[1] - b[1]) <= SPOT_PX and abs(a[2] - b[2]) <= SPOT_PX)


def rank_spots(spots: list) -> None:
    """12-14 (field test, greyed guesses): each spot of one window (a list, changed in place) gains its place among
    the spots on its side of the title bar, from that corner: the close mark 1, maximise 2, minimise 3. A smaller
    window draws its buttons a few pixels over, but in the same order."""
    for side in ("l", "r"):
        mine = sorted((s for s in spots if isinstance(s, list) and len(s) >= 3 and s[0] == side), key=lambda s: s[1])
        for k, s in enumerate(mine, 1):
            del s[3:]
            s.append(k)


def same_rank(a, b) -> bool:
    """Two spots at the same place in their title bars' rows (True when either has no place: a word from before)."""
    return not (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) >= 4 and len(b) >= 4
                and a[0] == b[0] and a[3] != b[3])


def alike(a: dict, b: dict) -> bool:
    """12-14 (field test, vocabulary): two pictures of one screen ({dh, fp, sd}) are one drawing: their hashes
    within 4 bits, or their prints within SAME (the folder icons of a file list: one hash, prints 0.13-0.19)."""
    da, db = str(a.get("dh") or ""), str(b.get("dh") or "")
    if not plain(da, a.get("sd", 99)) and not plain(db, b.get("sd", 99)):
        if bin(int(da, 16) ^ int(db, 16)).count("1") <= 4:
            return True
    va = decode(a["fp"]) if a.get("fp") else None
    vb = decode(b["fp"]) if b.get("fp") else None
    return va is not None and vb is not None and math.dist(va, vb) <= SAME


def _words(name: str) -> set[str]:
    return {w for w in re.split(r"[\s-]+", str(name).lower()) if w}


def verdict(name: str, effect: str) -> str | None:
    """12-14 (live trial): does what a click did say a guessed name is right ("agree"), wrong ("against"), or
    neither (None)? ``effect`` is a word of vm/desktop.py's ``effect``: close, menu, toggle or "opens T"."""
    words, effect = _words(name), str(effect).lower()
    if not words or not effect:
        return None
    if effect.startswith("opens"):
        title = _words(effect) - {"opens"}
        if words & title:
            return "agree"
        return "against" if words & (AGREES["close"] | AGREES["toggle"]) else None
    if effect not in AGREES:
        return None
    if words & AGREES[effect] or effect in words:
        return "agree"
    if any(words & AGREES[other] for other in AGREES if other != effect):
        return "against"
    if effect == "close":   # a window gone is a plain thing to have done: most pictures do not do it
        return None if words & GONE_TOO else "against"
    return None


def rank(source: str) -> int:
    return SOURCES.index(source) if source in SOURCES else -1


class Vocabulary:
    def __init__(self, path: Path | str | None = None, today=None, clock=time.monotonic):
        self.path = Path(path) if path else None
        self.today = today or (lambda: date.today().isoformat())
        self.clock = clock
        self.words: list[dict] = []
        self.seen: dict[str, int] = {}
        self.asked: dict[str, str] = {}
        self.mixed: list[dict] = []        # 12-14: pictures beside different labels: {dh[], prints[<= 1]}
        self._mixed_prints: list[list] = []
        self.day = self.today()
        self.named_today = 0
        self.namer_calls = 0
        self._prints: list[list] = []      # decoded, parallel to words
        self._confirmed: set[str] = set()  # dHashes confirmed by a print this run
        self._session: set[str] = set()    # dHashes counted in seen this run
        self.dirty = False
        self._counts_dirty = False
        self._flushed = clock()
        self.load()

    # --- the file ---

    def load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.words = [w for w in data.get("words") or [] if isinstance(w, dict)]
        self.mixed = [m for m in data.get("mixed") or [] if isinstance(m, dict)][-MAX_MIXED:]
        self._settle_names()
        self.seen = {k: int(v) for k, v in (data.get("seen") or {}).items()}
        self.asked = {k: str(v) for k, v in (data.get("asked") or {}).items()}
        self.day = str(data.get("day") or self.today())
        self.named_today = int(data.get("named_today") or 0)
        if data.get("rev") != REV or data.get("recipe") != RECIPE:
            for w in self.words + self.mixed:   # another print model or crop (a macOS update): names, hashes stay
                w["prints"] = []
        self._prints = [[p for p in (decode(fp) for fp in w.get("prints") or []) if p] for w in self.words]
        self._mixed_prints = [[p for p in (decode(fp) for fp in m.get("prints") or []) if p] for m in self.mixed]
        self._roll()

    def _settle_names(self) -> None:
        """12-14 (field test, vocabulary): a file from before keeps only names that may go into her prompt; a word
        that varied (an empty name) is a mixed picture now, and one whose name is not plain is dropped."""
        words = []
        for w in self.words:
            if w.get("varies") or not w.get("name"):
                self.mixed.append({"dh": list(w.get("dh") or [])[-8:], "prints": list(w.get("prints") or [])[:1]})
                continue
            name = clean_name(w["name"])
            if name is None:
                continue
            w["name"] = name
            if w.get("source") == "vlm" and not w.get("proved"):
                # 12-14 (live trial): her sight's word was stored as fact; it is a guess, and one for a picture
                # unlike an earlier one of the same name is dropped, as ``learn`` would not have kept it
                kept = [k for v in words if v.get("name") == name for k in v.get("shapes") or []]
                mine = w.get("shapes") or []
                if kept and mine and not any(same_look(a, b) for a in mine for b in kept):
                    self.dirty = True
                    continue
                if not w.get("tentative"):
                    w["tentative"] = True
                    self.dirty = True
            words.append(w)
        if len(words) != len(self.words):
            self.dirty = True
        self.words = words
        self.mixed = self.mixed[-MAX_MIXED:]

    def save(self, force: bool = False) -> bool:
        """Write if a word changed; the counts alone at most every 5 minutes, or when ``force`` (close)."""
        if self.path is None:
            return False
        due = self._counts_dirty and (force or self.clock() - self._flushed >= FLUSH_EVERY)
        if not (self.dirty or due):
            return False
        self._prune()
        data = {"v": VERSION, "day": self.day, "named_today": self.named_today, "rev": REV, "recipe": RECIPE,
                "words": self.words, "mixed": self.mixed, "seen": self.seen, "asked": self.asked}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)
        self.dirty = self._counts_dirty = False
        self._flushed = self.clock()
        return True

    def _prune(self) -> None:
        cutoff = (date.fromisoformat(self.today()) - timedelta(days=ASK_AGAIN)).isoformat()
        self.asked = {k: v for k, v in self.asked.items() if v > cutoff}
        if len(self.seen) > MAX_SEEN:   # oldest first out (the dict keeps the order they were last counted)
            self.seen = dict(list(self.seen.items())[-MAX_SEEN:])

    # --- the day's budget (web/component.py's _roll/_spend) ---

    def _roll(self) -> None:
        day = self.today()
        if day != self.day:
            self.day, self.named_today = day, 0
            self.dirty = True

    def spend(self, per_day: int) -> bool:
        self._roll()
        if self.named_today >= per_day:
            return False
        self.named_today += 1
        self.dirty = True
        return True

    def left(self, per_day: int) -> int:
        self._roll()
        return max(0, per_day - self.named_today)

    # --- looking things up ---

    def _nearest(self, fp: str | None) -> tuple[int, float] | None:
        vec = decode(fp) if fp else None
        if vec is None:
            return None
        best = None
        for i, prints in enumerate(self._prints):
            for p in prints:
                d = math.dist(vec, p)
                if best is None or d < best[1]:
                    best = (i, d)
        return best

    def _by_dh(self, dh: str) -> int | None:
        return next((i for i, w in enumerate(self.words) if dh in (w.get("dh") or [])), None)

    def find(self, dh: str, fp: str | None, sd: float = 99.0) -> tuple[int, float] | None:
        """The word for a picture and how far it is: an exact hash (confirmed once by a print, or with no print
        to check it), else the nearest print within NEAR."""
        if not plain(dh, sd):
            i = self._by_dh(dh)
            if i is not None:
                # 12-13 (review): with no print to say otherwise (the parse prints at most 16 a frame, and a word
                # may have been kept before its picture had one) the exact hash is the word; a print that points
                # elsewhere still overrules it
                if dh in self._confirmed or not fp or not self._prints[i]:
                    return i, 0.0
                near = self._nearest(fp)
                if near is not None and near[0] == i and near[1] <= NEAR:
                    self._confirmed.add(dh)
                    return i, near[1]
        near = self._nearest(fp)
        if near is not None and near[1] <= NEAR:
            return near
        return None

    def _by_shape(self, shape: str, spot) -> tuple[int, bool] | None:
        """12-14 (field test, vocabulary): the one word whose picture has this shape, and whether it is sure (it
        was seen at this spot of its window too: the same button, drawn greyed) or a guess. Two names for one
        shape are no answer."""
        if not shape:
            return None
        found = [i for i, w in enumerate(self.words) if w.get("name") and not w.get("tentative")
                 and any(same_shape(shape, s) for s in w.get("shapes") or [])]
        if len({self.words[i]["name"] for i in found}) != 1:
            return None
        sure = [i for i in found if spot and any(same_spot(spot, s) and same_rank(spot, s)
                                                 for s in self.words[i].get("spots") or [])]
        if sure:
            return sure[0], True
        return (found[0], False) if not plain_shape(shape) and self._fits(found[0], shape, spot) else None

    def _fits(self, i: int, shape: str, spot) -> bool:
        """12-14 (field test, greyed guesses): can this picture be word i, by what the word was seen as? Its shape
        must look like one of the word's (``same_look``), and in a title bar it must stand at the same place in the
        row of pictures as the word did on that side. What the word does not know (no shapes, no spot there) is no
        evidence against it."""
        w = self.words[i]
        shapes = w.get("shapes") or []
        if shape and shapes and not any(same_look(shape, s) for s in shapes):
            return False
        sides = [s for s in w.get("spots") or [] if isinstance(s, (list, tuple)) and len(s) >= 4
                 and isinstance(spot, (list, tuple)) and len(spot) >= 4 and s[0] == spot[0]]
        return not sides or any(s[3] == spot[3] for s in sides)

    def covers(self, i: int, dh: str, shape: str = "", spot=None, sd: float = 99.0) -> bool:
        """Would word i be said of this picture (by its hash, or by a print near enough, with its look and place)?
        A picture it would not be said of is still worth asking about (``Eyes.flush_names``)."""
        w = self.words[i]
        if not w.get("name"):
            return False
        if not plain(dh, sd) and dh in (w.get("dh") or []):
            return True
        return self._fits(i, shape, spot) and self._looks(i, shape)

    def _looks(self, i: int, shape: str) -> bool:
        """12-14 (live trial): a tentative word (a guess from her sight, a click's effect seen once) spreads by print
        only to a picture whose shape is known and looks like one the word was kept with: her sight's "minimize" for
        a 6x2 line is said of no hollow square, and a word kept with no shape spreads to nothing."""
        w = self.words[i]
        if not w.get("tentative"):
            return True
        return bool(shape) and any(same_look(shape, s) for s in w.get("shapes") or [])

    def _remember(self, i: int, shape: str = "", spot=None) -> None:
        """Keep a word's shape and spot (up to 4 each), so its greyed picture is known by them."""
        w = self.words[i]
        if shape and not any(s == shape for s in w.get("shapes") or []):
            w["shapes"] = (list(w.get("shapes") or []) + [shape])[-SHAPES_PER_WORD:]
            self.dirty = True
        if spot and not any(same_spot(spot, s) for s in w.get("spots") or []):
            w["spots"] = (list(w.get("spots") or []) + [list(spot)])[-SPOTS_PER_WORD:]
            self.dirty = True

    def match(self, dh: str, fp: str | None, sd: float = 99.0, shape: str = "", spot=None) -> tuple[str, str] | None:
        """(name, guess) for a picture: a sure word is the name; a near one, or a tentative one, the guess.
        12-14: a picture no hash or print knows is tied by its shape (and its spot) to a word (``_by_shape``).
        12-14 (field test, greyed guesses): a word found by print alone (not its exact hash) that the picture does
        not look like, or that stood elsewhere in a title bar's row, is no answer (``_fits``): a greyed maximise was
        ``"minimise"?`` by print; its shape and place then say what it is."""
        found = self.find(dh, fp, sd)
        if found is not None and found[1] > 0 and not (
                self._fits(found[0], shape, spot)
                and (self._looks(found[0], shape) or (not plain(dh, sd) and dh in self.words[found[0]]["dh"]))):
            found = None
        if found is None:
            tied = self._by_shape(shape, spot)
            if tied is None:
                return None
            i, sure = tied
            w = self.words[i]
            w["hits"] = int(w.get("hits") or 0) + 1
            w["last"] = self.today()
            self._counts_dirty = True
            if not sure:
                return "", w["name"]
            if fp and not plain(dh, sd):   # the same button greyed: its picture is the word's too from now on
                self._add_picture(i, dh, fp, sd)
                self._confirmed.add(dh)
                self.dirty = True
            return w["name"], ""
        i, d = found
        w = self.words[i]
        if fp and not self._prints[i] and not plain(dh, sd):   # its first print: the hash is confirmed by it
            self._add_picture(i, dh, fp, sd)
            self._confirmed.add(dh)
            self.dirty = True
        if not w.get("name"):
            return None
        w["hits"] = int(w.get("hits") or 0) + 1
        w["last"] = self.today()
        self._counts_dirty = True
        if d <= SAME and not w.get("tentative"):
            self._remember(i, shape, spot)
            return w["name"], ""
        return "", w["name"]

    def known_dhashes(self) -> list[str]:
        """Hashes whose word is sure and confirmed: the helper makes no print for them (``--skip``)."""
        return sorted(dh for w in self.words if w.get("name") and not w.get("tentative")
                      for dh in w.get("dh") or [] if dh in self._confirmed and not plain(dh))

    # --- learning ---

    def _add_picture(self, i: int, dh: str, fp: str | None, sd: float) -> None:
        """Another picture of a word. 12-14 (review): a word's first print always (with none, its look cannot be
        matched), its others only while the vocabulary holds fewer than MAX_PRINTS: a shape tie or a learn on a full
        vocabulary grew it to 4 prints a word (1600, ~3.2 MB) and the next new word then evicted many at once. Only
        ``_new`` evicts (``_cap``), so a word's index never moves under a caller."""
        w = self.words[i]
        if dh and not plain(dh, sd) and dh not in w.setdefault("dh", []):
            w["dh"] = (w["dh"] + [dh])[-8:]
        vec = decode(fp) if fp else None
        room = not self._prints[i] or sum(len(p) for p in self._prints) < MAX_PRINTS
        if vec is not None and len(w.setdefault("prints", [])) < PRINTS_PER_WORD and room:
            if all(math.dist(vec, p) > 0.05 for p in self._prints[i]):
                w["prints"].append(fp)
                self._prints[i].append(vec)

    def _new(self, name: str, source: str, kind: str, dh: str, fp: str | None, sd: float, tentative: bool,
             shape: str = "", spot=None) -> int:
        today = self.today()
        self.words.append({"name": name, "tentative": tentative, "kind": kind, "dh": [], "prints": [],
                           "source": source, "hits": 0, "since": today, "last": today, "varies": False,
                           "shapes": [shape] if shape else [], "spots": [list(spot)] if spot else []})
        self._prints.append([])
        i = len(self.words) - 1
        self._add_picture(i, dh, fp, sd)
        self._cap()
        return min(i, len(self.words) - 1)

    # --- pictures that name nothing (12-14) ---

    def is_mixed(self, dh: str, fp: str | None, sd: float = 99.0) -> bool:
        """Has this picture stood beside different labels (a folder before "desk" and "games")?"""
        if not plain(dh, sd) and any(dh in (m.get("dh") or []) for m in self.mixed):
            return True
        vec = decode(fp) if fp else None
        return vec is not None and any(math.dist(vec, p) <= SAME for prints in self._mixed_prints for p in prints)

    def mark_mixed(self, dh: str, fp: str | None, sd: float = 99.0) -> None:
        """A picture seen beside different labels: kept apart from the words (it has no name), so no label names
        it again. A free word it had (label, did) is dropped (12-14: before, it stayed a word with an empty name)."""
        if plain(dh, sd) and not fp:
            return
        dhs, prints = [], []
        found = self.find(dh, fp, sd)
        if found is not None and found[1] <= SAME and self.words[found[0]].get("source") in ("label", "did"):
            w = self.words.pop(found[0])
            del self._prints[found[0]]
            self.dirty = True
            dhs, prints = list(w.get("dh") or []), list(w.get("prints") or [])[:1]
        if not plain(dh, sd) and dh not in dhs:
            dhs.append(dh)
        if not prints and fp and decode(fp) is not None:
            prints = [fp]
        vecs = [v for v in (decode(p) for p in prints) if v]
        for k, m in enumerate(self.mixed):   # already apart: a new hash of it joins (a write only then)
            known = list(m.get("dh") or [])
            if (any(h in known for h in dhs)
                    or any(math.dist(v, q) <= SAME for v in vecs for q in self._mixed_prints[k])):
                more = [h for h in dhs if h not in known]
                if more:
                    m["dh"] = (known + more)[-8:]
                    self.dirty = True
                return
        self.dirty = True
        self.mixed.append({"dh": dhs[-8:], "prints": prints})
        self._mixed_prints.append(vecs)
        if len(self.mixed) > MAX_MIXED:
            del self.mixed[0]
            del self._mixed_prints[0]

    def learn(self, name: str, dh: str, fp: str | None, source: str = "told", kind: str = "icon",
              sd: float = 99.0, shape: str = "", spot=None) -> bool:
        """A name from her (told) or her sight (vlm). False when the name is not plain (``clean_name``) or not
        kept. 12-14 (live trial): her sight's name is a guess (tentative), kept with the picture's shape and spot;
        over a click's effect it is sure only when the two agree (``verdict``), and a click's effect (or a guess a
        click proved) is kept over a guess that disagrees with it. Her sight's word is not kept for a picture unlike
        those it already names (``_unlike``)."""
        name = clean_name(name)
        if name is None or (plain(dh, sd) and not fp):
            return False
        guess = source == "vlm"
        if guess and self._unlike(name, shape):
            return False
        found = self.find(dh, fp, sd)
        if found is not None and found[1] <= SAME:
            w = self.words[found[0]]
            if rank(source) < rank(w.get("source", "")):
                return False
            if guess and (w.get("source") == "did" or w.get("proved")):
                # what her own click did outweighs a guess that says otherwise; 12-14 (review): a guess her click
                # proved too (its source stays "vlm"), else her sight's next, different guess undid the proof
                if name != w.get("name") and verdict(name, w.get("name", "")) != "agree":
                    return False
                if w.get("source") == "did":
                    w.update(name=name, source=source, tentative=False, varies=False, last=self.today(),
                             proved="did")
            elif guess and w.get("source") == "vlm" and w.get("name") == name:
                pass               # asked again and said the same: still only her sight's word
            else:
                w.update(name=name, source=source, tentative=guess, varies=False, last=self.today())
                w.pop("proved", None)
            self._add_picture(found[0], dh, fp, sd)
            self._remember(found[0], shape, spot)
        elif not fp:
            return False   # 12-13 (review): a new word needs a print, or it could never be found again
        else:
            self._new(name, source, kind, dh, fp, sd, tentative=guess, shape=shape, spot=spot)
        self.dirty = True
        return True

    def learn_hint(self, name: str, dh: str, fp: str | None, kind: str = "icon", sd: float = 99.0, shape: str = "",
                   spot=None) -> bool:
        """M41 (12-14): the seer's hint for a picture, made a word because what her own click did agrees with it (the
        caller has checked ``verdict``), exactly as her sight's guess is made sure (``learn_effect``). It is kept as
        her sight's word, proved by her click (``source: vlm, proved: did, seer: true``), over a click's effect or a
        guess; never over a label, her own word or a word already proved. False when nothing was kept. 12-14
        (review): called by ``learn_effect`` (``hint=``), which knows what the click found; and, as round 3 keeps
        her sight's guess, never for a mixed picture (``is_mixed``) or a name already given to pictures unlike this
        one (``_unlike``: the maximise called "minimize")."""
        name = clean_name(name)
        if name is None or (plain(dh, sd) and not fp):
            return False
        if self.is_mixed(dh, fp, sd) or self._unlike(name, shape):
            return False
        found = self.find(dh, fp, sd)
        if found is not None and found[1] <= SAME:
            w = self.words[found[0]]
            if w.get("source") in ("told", "label") or (w.get("source") == "vlm" and not w.get("tentative")):
                return False
            w.update(name=name, source="vlm", tentative=False, varies=False, proved="did", seer=True,
                     last=self.today())
            self._add_picture(found[0], dh, fp, sd)
            self._remember(found[0], shape, spot)
        elif not fp:
            return False
        else:
            i = self._new(name, "vlm", kind, dh, fp, sd, tentative=False, shape=shape, spot=spot)
            self.words[i].update(proved="did", seer=True)
        self.dirty = True
        return True

    def knows(self, dh: str, sd: float = 99.0) -> bool:
        """Has any word (sure or a guess) this exact picture's hash?"""
        return not plain(dh, sd) and self._by_dh(dh) is not None

    def _unlike(self, name: str, shape: str) -> bool:
        """12-14 (live trial): does a word of this name already stand for pictures that do not look like this one?
        Her sight called a 6x6 hollow square (maximise) "minimize" after a 6x2 line (minimise): two drawings, one
        name, and at least one of them wrong."""
        if not shape:
            return False
        kept = [s for w in self.words if w.get("name") == name for s in w.get("shapes") or []]
        return bool(kept) and not any(same_look(shape, s) for s in kept)

    def saw_label(self, dh: str, fp: str | None, label: str, sd: float = 99.0, shape: str = "", spot=None) -> None:
        """An icon beside a word: the word names the icon, unless the same picture has stood beside others (then
        it is mixed, and names nothing). 12-14 (field test): a label of more than three words names nothing, and
        the scene teaches only from the stable interface (``_Builder.teach_labels``), never a list's rows."""
        if len(str(label).split()) > LABEL_WORDS:
            return
        name = name_from(label)
        if not name or (plain(dh, sd) and not fp) or self.is_mixed(dh, fp, sd):
            return
        found = self.find(dh, fp, sd)
        if found is None or found[1] > SAME:
            if not fp:
                return   # 12-13 (review): a print-less word is never found again; one a frame filled the file
            self._new(name, "label", "icon", dh, fp, sd, tentative=False, shape=shape, spot=spot)
            self.dirty = True
            return
        w = self.words[found[0]]
        if w.get("source") == "told" or (w.get("source") == "vlm" and not w.get("tentative")):
            return
        if w.get("source") in ("did", "vlm"):   # 12-14 (live trial): a label settles her sight's guess too
            w.update(name=name, source="label", tentative=False)
            w.pop("proved", None)
            self.dirty = True
        elif w.get("name") != name:
            self.mark_mixed(dh, fp, sd)
            return
        self._remember(found[0], shape, spot)

    def learn_effect(self, dh: str, fp: str | None, effect: str, kind: str = "icon", sd: float = 99.0,
                     shape: str = "", spot=None, hint: str | None = None) -> bool:
        """What clicking a nameless icon did: a tentative name, made sure the second time, cleared by a
        different effect. M41 (12-14): ``hint`` is the seer's word for the picture; it becomes a word
        (``learn_hint``) when this click agrees with it and the picture had, before the click, no word, a guess, or
        a click's word that this click repeats: never when the click cleared a word the picture's clicks disagree
        on (a menu once, a close now: the picture is not to be trusted yet). True when the hint became a word."""
        name = clean_name(effect)
        if not name or (plain(dh, sd) and not fp):
            return False
        found = self.find(dh, fp, sd)
        hint = clean_name(hint) if hint else None
        # judged before the click's own word joins the vocabulary (it would make any shape look like the name's)
        promote = (hint is not None and verdict(hint, name) == "agree" and not self.is_mixed(dh, fp, sd)
                   and not self._unlike(hint, shape))
        if promote and found is not None and found[1] <= SAME:
            before = self.words[found[0]]
            promote = ((before.get("source") == "vlm" and before.get("tentative"))
                       or (before.get("source") == "did" and before.get("name") == name))
        self._effect(found, name, dh, fp, kind, sd, shape, spot)
        return promote and self.learn_hint(hint, dh, fp, kind, sd, shape=shape, spot=spot)

    def _effect(self, found, name: str, dh: str, fp: str | None, kind: str, sd: float, shape: str, spot) -> None:
        if found is None or found[1] > SAME:
            if not fp:
                return
            self._new(name, "did", kind, dh, fp, sd, tentative=True, shape=shape, spot=spot)
            self.dirty = True
            return
        w = self.words[found[0]]
        if w.get("source") == "vlm" and w.get("tentative"):
            # 12-14 (live trial): her own click tests her sight's guess: an effect that agrees makes it sure, one
            # that says otherwise clears it (the effect is then the tentative word), and any other leaves it
            said = verdict(w.get("name", ""), name)
            if said == "agree":
                w.update(tentative=False, proved="did", last=self.today())
                self._remember(found[0], shape, spot)
                self.dirty = True
            elif said == "against":
                w.update(name=name, source="did", tentative=True, last=self.today())
                w.pop("proved", None)
                self._remember(found[0], shape, spot)
                self.dirty = True
            return
        if w.get("source") != "did":
            return
        if w.get("name") == name:
            if w.get("tentative"):
                w["tentative"] = False
                self.dirty = True
            self._remember(found[0], shape, spot)
        else:
            del self.words[found[0]]
            del self._prints[found[0]]
            self.dirty = True

    # --- what is worth asking about ---

    def new_session(self) -> None:
        self._session = set()

    def saw(self, dh: str, sd: float = 99.0) -> None:
        """Counted once per run (12-13: repeated looks would pass "seen twice" in seconds)."""
        if plain(dh, sd) or dh in self._session:
            return
        self._session.add(dh)
        count = self.seen.pop(dh, 0) + 1
        self.seen[dh] = count
        self._counts_dirty = True
        if len(self.seen) > MAX_SEEN:
            self.seen.pop(next(iter(self.seen)))

    def worth_asking(self, dh: str, sd: float = 99.0) -> bool:
        if plain(dh, sd) or self.seen.get(dh, 0) < 2 or self._by_dh(dh) is not None:
            return False
        when = self.asked.get(dh)   # the day it may be asked again
        return when is None or when <= self.today()

    def mark_asked(self, dh: str, ok: bool) -> None:
        """Not again for 7 days; after a failure, for 1 (stored as the day it may be asked again)."""
        wait = ASK_AGAIN if ok else ASK_AFTER_FAIL
        self.asked[dh] = (date.fromisoformat(self.today()) + timedelta(days=wait)).isoformat()
        self.dirty = True

    # --- limits ---

    def _cap(self) -> None:
        """At most 400 words and 800 prints. Out first: free words (label, did) before paid ones (vlm, told);
        among them those unseen for 30 days, then the fewest hits."""
        def total() -> int:
            return sum(len(p) for p in self._prints)

        while len(self.words) > MAX_WORDS or total() > MAX_PRINTS:
            month = (date.fromisoformat(self.today()) - timedelta(days=30)).isoformat()
            i = min(range(len(self.words)), key=lambda i: (
                self.words[i].get("source") in ("vlm", "told"),
                (self.words[i].get("last") or "") >= month,
                int(self.words[i].get("hits") or 0)))
            del self.words[i]
            del self._prints[i]

    def stats(self, per_day: int = 12) -> dict:
        return {"known": sum(1 for w in self.words if w.get("name") and not w.get("tentative")),
                "mixed": len(self.mixed),
                "tentative": sum(1 for w in self.words if w.get("name") and w.get("tentative")),
                "named_today": self.named_today, "left": self.left(per_day)}
