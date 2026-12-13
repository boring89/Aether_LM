"""Her visual vocabulary (M40, 12-13): pictures she has a word for.

An icon with no text is shown as ``icon ?`` until she has a word for it. Words come from four places, and a
better source replaces a worse one (told > label > vlm > did):

- **told**: she said it herself, ``NAME #7 close``;
- **label**: the icon stood next to a word (the folder before "desk"); if one picture collects two different
  words (a folder before "desk" and before "games") it is marked ``varies`` and given no name;
- **vlm**: her sight (the model with its vision projector) named it, at most a few a day (``Namer``);
- **did**: what clicking it did (the window closed: ``close``; a menu appeared: ``menu``; a title T came up:
  ``opens T``; a toggle flipped: ``toggle``). That is tentative (``icon close?``) until the same thing happens
  again; a different effect clears it.

A picture is known by its dHash (16 hex digits, exact) and its feature prints (Vision, 768 numbers, kept as
float16). A print within 0.15 of a word's is that word; within 0.35 a guess (``icon close?``). Measured on the
fixtures: the same icon elsewhere on a screen 0.07-0.08, two folder icons 0.13-0.19, unlike icons 0.4-1.1.

The file (base/mind/eyes.json) is written whole and atomically, and only when a word changed or, for the
counts, at most every 5 minutes and at close: 800 prints are ~1.6 MB.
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
    text = " ".join(str(text).lower().split())
    return text if NAME.fullmatch(text) else None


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
        self.seen = {k: int(v) for k, v in (data.get("seen") or {}).items()}
        self.asked = {k: str(v) for k, v in (data.get("asked") or {}).items()}
        self.day = str(data.get("day") or self.today())
        self.named_today = int(data.get("named_today") or 0)
        if data.get("rev") != REV or data.get("recipe") != RECIPE:
            for w in self.words:    # another print model or crop (a macOS update): names and hashes stay
                w["prints"] = []
        self._prints = [[p for p in (decode(fp) for fp in w.get("prints") or []) if p] for w in self.words]
        self._roll()

    def save(self, force: bool = False) -> bool:
        """Write if a word changed; the counts alone at most every 5 minutes, or when ``force`` (close)."""
        if self.path is None:
            return False
        due = self._counts_dirty and (force or self.clock() - self._flushed >= FLUSH_EVERY)
        if not (self.dirty or due):
            return False
        self._prune()
        data = {"v": VERSION, "day": self.day, "named_today": self.named_today, "rev": REV, "recipe": RECIPE,
                "words": self.words, "seen": self.seen, "asked": self.asked}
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

    def match(self, dh: str, fp: str | None, sd: float = 99.0) -> tuple[str, str] | None:
        """(name, guess) for a picture: a sure word is the name; a near one, or a tentative one, the guess."""
        found = self.find(dh, fp, sd)
        if found is None:
            return None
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
            return w["name"], ""
        return "", w["name"]

    def known_dhashes(self) -> list[str]:
        """Hashes whose word is sure and confirmed: the helper makes no print for them (``--skip``)."""
        return sorted(dh for w in self.words if w.get("name") and not w.get("tentative")
                      for dh in w.get("dh") or [] if dh in self._confirmed and not plain(dh))

    # --- learning ---

    def _add_picture(self, i: int, dh: str, fp: str | None, sd: float) -> None:
        w = self.words[i]
        if dh and not plain(dh, sd) and dh not in w.setdefault("dh", []):
            w["dh"] = (w["dh"] + [dh])[-8:]
        vec = decode(fp) if fp else None
        if vec is not None and len(w.setdefault("prints", [])) < PRINTS_PER_WORD:
            if all(math.dist(vec, p) > 0.05 for p in self._prints[i]):
                w["prints"].append(fp)
                self._prints[i].append(vec)

    def _new(self, name: str, source: str, kind: str, dh: str, fp: str | None, sd: float, tentative: bool) -> int:
        today = self.today()
        self.words.append({"name": name, "tentative": tentative, "kind": kind, "dh": [], "prints": [],
                           "source": source, "hits": 0, "since": today, "last": today, "varies": False})
        self._prints.append([])
        i = len(self.words) - 1
        self._add_picture(i, dh, fp, sd)
        self._cap()
        return min(i, len(self.words) - 1)

    def learn(self, name: str, dh: str, fp: str | None, source: str = "told", kind: str = "icon",
              sd: float = 99.0) -> bool:
        """A name from her (told) or her sight (vlm). False when the name is not 1-24 of [a-z0-9 -]."""
        name = clean_name(name)
        if name is None or (plain(dh, sd) and not fp):
            return False
        found = self.find(dh, fp, sd)
        if found is not None and found[1] <= SAME:
            w = self.words[found[0]]
            if rank(source) < rank(w.get("source", "")):
                return False
            w.update(name=name, source=source, tentative=False, varies=False, last=self.today())
            self._add_picture(found[0], dh, fp, sd)
        elif not fp:
            return False   # 12-13 (review): a new word needs a print, or it could never be found again
        else:
            self._new(name, source, kind, dh, fp, sd, tentative=False)
        self.dirty = True
        return True

    def saw_label(self, dh: str, fp: str | None, label: str, sd: float = 99.0) -> None:
        """An icon beside a word: the word names the icon, unless the same picture has stood beside others."""
        name = clean_name(re.sub(r"[^a-z0-9 -]", "", str(label).lower()).strip()[:24])
        if not name or (plain(dh, sd) and not fp):
            return
        found = self.find(dh, fp, sd)
        if found is None or found[1] > SAME:
            if not fp:
                return   # 12-13 (review): a print-less word is never found again; one a frame filled the file
            self._new(name, "label", "icon", dh, fp, sd, tentative=False)
            self.dirty = True
            return
        w = self.words[found[0]]
        if w.get("source") in ("told", "vlm"):
            return
        if w.get("source") == "did":
            w.update(name=name, source="label", tentative=False)
            self.dirty = True
        elif w.get("name") and w["name"] != name and not w.get("varies"):
            w.update(name="", varies=True)
            self.dirty = True

    def learn_effect(self, dh: str, fp: str | None, effect: str, kind: str = "icon", sd: float = 99.0) -> None:
        """What clicking a nameless icon did: a tentative name, made sure the second time, cleared by a
        different effect."""
        name = clean_name(effect[:24])
        if not name or (plain(dh, sd) and not fp):
            return
        found = self.find(dh, fp, sd)
        if found is None or found[1] > SAME:
            if not fp:
                return
            self._new(name, "did", kind, dh, fp, sd, tentative=True)
            self.dirty = True
            return
        w = self.words[found[0]]
        if w.get("source") != "did":
            return
        if w.get("name") == name:
            if w.get("tentative"):
                w["tentative"] = False
                self.dirty = True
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
                "tentative": sum(1 for w in self.words if w.get("name") and w.get("tentative")),
                "named_today": self.named_today, "left": self.left(per_day)}
