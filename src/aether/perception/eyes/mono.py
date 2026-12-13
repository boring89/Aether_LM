"""Monospaced text as a grid of characters (M40, 12-14, field test: terminals and games drawn in characters).

OCR reads a terminal as prose. Its language correction made "ls -la" "1s -la", "notes.txt" "notes,txt" and
"drwxr-xr-x" "druxr-xr-x"; it read a map's "|" as "1" and "@" as "e", and dropped whole rows of a map
("|........|") and the second "root" of a listing. A person reads such a screen by its cells: in a monospaced
region every character stands in a cell of one width on rows of one height, and one character is always one
picture. So the helper (eyes.swift ``monospaced``) finds the regions whose lines stand on such a lattice, reads them
a second time with en-US only and no language correction, and cuts them into cells, each cell's ink a glyph class
(one per picture) with its likeliest characters by shape (the monospaced fonts macOS ships, drawn large).

Here each class gets its character by votes: every word of both readings that covers as many inked cells as it
has characters lends each of its characters to the class in that cell. A letter OCR misread once ("1s") is read
right from the other places the same picture stands ("localhost", "-la"); a row OCR dropped is read from its cells
("|........|"). Votes give way to the shape where they cannot both hold: on a whole-pixel lattice (a terminal) one
character is one picture, so a class whose reading belongs to another class with more votes (the "@" read as "e"
beside the real "e") takes the best shape no other class holds; a comma that does not reach below the baseline is
a full stop. Nothing here knows a program or a game: it is cells, pictures and votes.

Rows whose cells are mostly not words (a map: walls, floor, things on it) are said with columns: where each rarer
glyph stands ("@ col 16"), so she can tell what is next to what.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict

# what OCR writes for a character that is plainly another in a monospaced English region (12-14: "Хp:1/0" had a
# Cyrillic X; "•" for a full stop)
HOMOGLYPHS = str.maketrans({
    "Х": "X", "х": "x", "А": "A", "а": "a", "В": "B", "Е": "E", "е": "e", "К": "K", "М": "M", "Н": "H", "О": "O",
    "о": "o", "Р": "P", "р": "p", "С": "C", "с": "c", "Т": "T", "у": "y", "І": "I", "і": "i", "Ѕ": "S", "ѕ": "s",
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N", "Ο": "O", "ο": "o",
    "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X", "•": ".", "·": ".", "‘": "'", "’": "'", "“": '"', "”": '"', "—": "-",
    "–": "-", "−": "-", "¦": "|", "｜": "|", "‹": "<", "›": ">",   # 12-14 (field test): "‹stdio.h›"
})
FIRST, SECOND = 1.0, 1.0      # the two readings weigh alike: each is wrong where the other is right
SHAPE_FLOOR = 0.55            # a class no reading covers takes its best shape only when it fits this well
MAP_WORDS = 0.5               # a row less than half letters and digits is map-like: its glyphs get columns
RARE = 3                      # in map-like rows, a glyph seen at most this often is a thing (not wall or floor)
MAX_MARKS = 8


def _cells(region: dict) -> dict[int, list[int]]:
    return {row["r"]: row["c"] for row in region["rows"]}


def _row_of(region: dict, y: float) -> int:
    return int((y - region["y0"]) // region["lh"])


def _covered(region: dict, word: dict) -> tuple[int, list[int]] | None:
    """The row and the cells (columns) a word's box covers: the cells whose centres lie inside it."""
    p, x0 = region["p"], region["x0"]
    row = _row_of(region, word["y"] + word["h"] / 2)
    # a narrow glyph at a word's end ("." "|") may stop short of its cell's centre: a third of a cell of slack
    first = math.ceil((word["x"] - x0) / p - 0.5 - 0.3)
    last = math.floor((word["x"] + word["w"] - x0) / p - 0.5 + 0.3)
    if last < first:
        return None
    return row, list(range(max(0, first), min(region["cols"], last + 1)))


def votes(region: dict, first: list[dict], carets=frozenset()) -> dict[int, Counter]:
    """Each class's readings, from every word of the first reading (``first``: the frame's lines) and of the second
    (``region["lines"]``) that lies in the region and covers exactly as many inked cells as it has characters.
    12-14 (live trial): a caret's cell (``carets``: (row, col)) lends no vote: "eaglel" lends "eagle" to its five
    letters and nothing to the caret, and "eagle" read without it still covers its five."""
    grid = _cells(region)
    solid = {g["id"] for g in region["glyphs"] if g.get("solid")}
    out: dict[int, Counter] = defaultdict(Counter)
    for weight, lines in ((FIRST, first), (SECOND, region.get("lines") or [])):
        for line in lines:
            for word in line.get("words") or []:
                text = str(word["t"]).translate(HOMOGLYPHS)
                place = _covered(region, word)
                if place is None or place[0] not in grid:
                    continue
                row = grid[place[0]]
                mine = {k for k in place[1] if (place[0], k) in carets}
                cols = _run(row, place[1], len(text), solid)
                if cols is None and mine:
                    cols = _run(row, [k for k in place[1] if k not in mine], len(text), solid)
                for k, ch in zip(cols or (), text):
                    if k not in mine:
                        out[row[k]][ch] += weight
    return out


def _run(row: list[int], cols: list[int], n: int, solid: set[int]) -> list[int] | None:
    """The cells (columns) a word of ``n`` characters stands on: all the inked cells it covers when they are ``n``;
    else the one run of ``n`` inked cells side by side among them (a word box OCR left padded takes in the end of the
    word before it: "6 desk")."""
    inked = [k for k in cols if row[k] and row[k] not in solid]
    if len(inked) == n:
        return inked
    runs, run = [], []
    for k in cols:
        if row[k] and row[k] not in solid:
            run.append(k)
        else:
            runs.append(run)
            run = []
    runs.append(run)
    fit = [r for r in runs if len(r) == n]
    return fit[0] if len(fit) == 1 else None


def carets(region: dict, strokes) -> set[tuple[int, int]]:
    """12-14 (live trial): the cells a text caret stands in (the helper's ``strokes`` that reach above and below the
    letters beside them, or stand alone), when the cell holds only a thin stroke: read as a character it was "|"
    ("koala plume eagle|"), and she typed it back. Blank in the rows; the caret rule (scene.py) still finds it.
    12-14 (review): with the caret rule's guards, since a blank cell deletes a character OCR may have read right. In a
    font whose "|" reaches below the baseline (as terminals' usual monospaced fonts draw it) a pipe passed as a caret,
    and "cat notes.txt | sort" read "cat notes.txt   sort". A stroke with a blank cell on each side and ink further
    along its row on both is a divider between words; a caret touches a letter, ends a line or stands on an empty
    one. And a screen shows one caret: two or more such strokes in a region are pipes or a map's walls, all kept."""
    glyphs = {g["id"]: g for g in region["glyphs"]}
    p, x0 = region["p"], region["x0"]
    found = set()
    for x, y, w, h, top, low in strokes or []:
        if top >= 0 and not (top > y and low < y + h - 1):
            continue   # a letter's stem
        cx, cy = x + w / 2, y + h / 2
        for row in region["rows"]:
            if not row["y"] <= cy < row["y"] + row["h"]:
                continue
            k = math.floor((cx - x0) / p)
            cls = row["c"][k] if 0 <= k < len(row["c"]) else 0
            if cls and glyphs[cls]["b"][2] <= max(2, w + 1) and not glyphs[cls].get("solid") \
                    and not _divider(row["c"], k):
                found.add((row["r"], k))
    return found if len(found) == 1 else set()


def _divider(cells: list[int], k: int) -> bool:
    """A cell between two blank ones, with ink further left and further right on its row: "a | b", not "eagle|"."""
    blank = lambda j: not (0 <= j < len(cells)) or not cells[j]  # noqa: E731
    return blank(k - 1) and blank(k + 1) and any(cells[:k - 1]) and any(cells[k + 2:])


def rules(region: dict, said: dict[int, Counter]) -> set[int]:
    """12-14 (live trial): classes that are a rule beside the text, not characters: a thin stroke no reading covers,
    from the top of its cell to the bottom, in the first or the last column on every row (a window's frame or a text
    view's border the lattice took in; the helper now keeps such ink out of the cells). Said "|", it began every line
    of an editor. A map's wall stands among its rows' other glyphs, and a message line has none in that column."""
    glyphs = {g["id"]: g for g in region["glyphs"]}
    inked = [row for row in region["rows"] if any(row["c"])]
    if len(inked) < 2:
        return set()
    out = set()
    for k in {0, region["cols"] - 1}:
        column = {row["c"][k] if k < len(row["c"]) else 0 for row in inked}
        if len(column) != 1:
            continue
        cls = column.pop()
        g = glyphs.get(cls)
        if g and not said[cls] and g["b"][2] <= 4 and g["b"][1] <= 1 and \
                all(g["b"][1] + g["b"][3] >= row["h"] - 1 for row in inked):
            out.add(cls)
    return out


def _shapes(glyph: dict) -> dict[str, float]:
    return {str(c): float(s) for c, s in glyph.get("t") or []}


def _punctuation(ch: str, glyph: dict, region: dict) -> str:
    """A comma reaches below the baseline, a full stop sits on it (OCR wrote "notes,txt" in both readings)."""
    bottom = glyph["b"][1] + glyph["b"][3]
    below = bottom - region["base"] >= max(2, 0.15 * region["cap"])
    pairs = {",": ".", ";": ":"}
    if ch in pairs and not below:
        return pairs[ch]
    if ch in ".:" and below:
        return {".": ",", ":": ";"}[ch]
    return ch


def _cursor_edges(region: dict) -> set[int]:
    """Classes that are only the edge of a block cursor spilling into the next cell (a lattice a pixel off): ink at
    most 2 px wide, against the solid cell's side, as tall as its ink. Never letters."""
    glyphs = {g["id"]: g for g in region["glyphs"]}
    cw = math.ceil(region["p"])
    out = set()
    for row in region["rows"]:
        for k, cls in enumerate(row["c"]):
            if not cls or not glyphs[cls].get("solid"):
                continue
            tall = glyphs[cls]["b"][3]
            for j, touches in ((k - 1, lambda b: b[0] + b[2] >= cw - 1), (k + 1, lambda b: b[0] <= 0)):
                other = row["c"][j] if 0 <= j < len(row["c"]) else 0
                b = glyphs[other]["b"] if other else None
                if b and b[2] <= 2 and touches(b) and b[3] >= tall - 1:
                    out.add(other)
    return out


def characters(region: dict, first: list[dict], caret=frozenset()) -> dict[int, str]:
    """Each glyph class's character: its readings first, its shape where they fail; " " for a solid cell (a
    terminal's block cursor), "?" for a picture nothing reads.

    12-14 (field test, dense terminals): in a ``dense`` region (the helper matched its pictures exactly past 160
    shapes: rows on a fractional line pitch draw each letter a few ways) one character is several classes, each a
    pixel higher or lower in its row. There a class keeps what its votes say: no class gives way to another holding
    its character (the second "0" became "g"), and no full stop is told from a comma by a baseline the rows do not
    share (every "." of half the rows read ",")."""
    if region.get("dense"):
        return _by_votes(region, first, caret)
    glyphs = {g["id"]: g for g in region["glyphs"]}
    cursor = _cursor_edges(region)
    said = votes(region, first, caret)
    chosen: dict[int, str] = {}
    held: dict[str, float] = {}    # a character -> the votes of the class holding it
    for cls in sorted(glyphs, key=lambda c: -sum(said[c].values())):
        g = glyphs[cls]
        if g.get("solid") or cls in cursor:
            chosen[cls] = " "
            continue
        shapes = _shapes(g)
        floor = min(shapes.values(), default=0.0) - 0.1
        top = max(shapes.values(), default=0.0)
        heard = said[cls]
        if sum(heard.values()) <= max(FIRST, SECOND) and top >= SHAPE_FLOOR:
            # 12-14 (review): one reading alone, of a character the picture looks nothing like (none of its shapes),
            # does not outvote a shape that fits: a map with no other line beside it had its "@" read once as "c"
            heard = Counter({ch: n for ch, n in heard.items() if ch in shapes})
        total = sum(heard.values())

        def score(ch: str) -> float:
            share = heard[ch] / total if total else 0.0
            return share + shapes.get(ch, floor)

        options = sorted(set(heard) | set(shapes), key=score, reverse=True)
        # another class read the same with more votes, and this picture does not look like it: it is something else
        # (the "@" OCR read as "e"). A picture that does look like it is the same character drawn otherwise (bold,
        # as a listing's directories; or a pixel over, on a lattice of fractional pitch), so it keeps it
        options = [ch for ch in options if held.get(ch, 0) <= heard[ch]
                   or shapes.get(ch, floor) >= top - 0.1] or options
        best = options[0] if options else "?"
        if not heard and shapes.get(best, 0) < SHAPE_FLOOR:
            best = "?"
        best = _punctuation(best, g, region)
        chosen[cls] = best
        held[best] = max(held.get(best, 0), heard[best])
    return chosen


def _by_votes(region: dict, first: list[dict], caret=frozenset()) -> dict[int, str]:
    """A dense region's classes: each its likeliest reading by votes, its shape breaking ties and standing in where no
    reading covers it."""
    said = votes(region, first, caret)
    chosen: dict[int, str] = {}
    for g in region["glyphs"]:
        if g.get("solid"):
            chosen[g["id"]] = " "
            continue
        shapes = _shapes(g)
        heard = said[g["id"]]
        if heard:
            chosen[g["id"]] = max(heard, key=lambda ch: (heard[ch], shapes.get(ch, 0.0)))
        else:
            best = max(shapes, key=shapes.get, default="?")
            chosen[g["id"]] = best if shapes.get(best, 0.0) >= SHAPE_FLOOR else "?"
    return chosen


def rows(region: dict, first: list[dict], strokes=()) -> list[dict]:
    """The region's rows as lines (``{"t", "c", "f", "words", "grid"}``, the helper's line shape), each read from its
    cells with its spacing kept (a column of a listing stays where it is), and for map-like rows the columns of
    their rarer glyphs. 12-14 (live trial): a caret's cell and a rule beside the text are blank (``carets``,
    ``rules``)."""
    caret = carets(region, strokes)
    chars = characters(region, first, caret)
    blank = rules(region, votes(region, first, caret))
    p, lh, x0, y0 = region["p"], region["lh"], region["x0"], region["y0"]
    glyphs = {g["id"]: g for g in region["glyphs"]}
    read = [(row, [chars.get(c, " ") if c and c not in blank and (row["r"], k) not in caret else " "
                   for k, c in enumerate(row["c"])]) for row in region["rows"]]
    maplike = []
    for row, cells in read:
        inked = [ch for ch in cells if ch != " "]
        if inked and sum(ch.isalnum() for ch in inked) < MAP_WORDS * len(inked):
            maplike.append(row["r"])
    seen = Counter(ch for row, cells in read if row["r"] in maplike for ch in cells if ch != " ")
    out = []
    for row, cells in read:
        inked = [k for k, ch in enumerate(cells) if ch != " "]
        if not inked:
            continue
        a, b = inked[0], inked[-1]
        words, k = [], a
        while k <= b:
            if cells[k] == " ":
                k += 1
                continue
            j = k
            while j <= b and cells[j] != " ":
                j += 1
            boxes = [(x0 + c * p + glyphs[row["c"][c]]["b"][0], row["y"] + glyphs[row["c"][c]]["b"][1],
                      glyphs[row["c"][c]]["b"][2], glyphs[row["c"][c]]["b"][3]) for c in range(k, j)]
            left, top = min(bx[0] for bx in boxes), min(bx[1] for bx in boxes)
            words.append({"t": "".join(cells[k:j]), "x": round(left), "y": round(top),
                          "w": round(max(bx[0] + bx[2] for bx in boxes) - left),
                          "h": round(max(bx[1] + bx[3] for bx in boxes) - top), "ink": region.get("ink", 200)})
            k = j
        text = "".join(cells[a:b + 1])
        left = x0 + a * p
        top = y0 + row["r"] * lh
        info = {"row": row["r"] - region["rows"][0]["r"] + 1, "cols": (a + 1, b + 1)}
        if row["r"] in maplike:
            info["marks"] = [(ch, k + 1) for k, ch in enumerate(cells)
                             if ch != " " and seen[ch] <= RARE][:MAX_MARKS]
        out.append({"t": text, "c": 1.0, "words": words, "grid": info,
                    "f": [left / region["W"], top / region["H"], (b + 1 - a) * p / region["W"], lh / region["H"]]})
    return out


def _inside(line: dict, region: dict, w: int, h: int) -> bool:
    x, y, lw, lhh = line["f"]
    cx, cy = (x + lw / 2) * w, (y + lhh / 2) * h
    return region["x"] - region["p"] <= cx <= region["x"] + region["w"] + region["p"] and \
        region["y"] - region["lh"] / 2 <= cy <= region["y"] + region["h"] + region["lh"] / 2


def apply(raw: dict) -> dict:
    """The parse with each monospaced region's OCR lines replaced by the rows read from its cells (a copy; the
    parse is kept as recorded). Everything after (text, carets, M39's ``lines``, text clicks) reads the rows."""
    regions = raw.get("mono") or []
    if not regions:
        return raw
    w, h = raw["w"], raw["h"]
    lines = list(raw["lines"])
    for index, region in enumerate(regions):
        region = {**region, "W": w, "H": h}
        first = [l for l in lines if not l.get("grid") and _inside(l, region, w, h)]
        if not first:
            continue
        inks = [wd.get("ink", 0) for l in first for wd in l["words"] if len(wd["t"]) > 1]
        region["ink"] = sorted(inks)[len(inks) // 2] if inks else 200
        made = rows(region, first, raw.get("strokes") or ())
        for line in made:
            line["grid"]["region"] = index
        lines = [l for l in lines if not any(l is f for f in first)] + made
    return {**raw, "lines": lines}
