"""Puzzles with one right answer (M30), made here and checked here: Aether's play needs a fair judge.

Each maker takes a ``random.Random`` and a ``level`` (1 easy .. 5 hard) and returns a ``Puzzle``:
the question, the right answer, and a ``check`` that accepts the answer however it is written
(spaces, case, punctuation). Nothing is downloaded: the puzzles are generated, so they never run out.
"""

from __future__ import annotations

import itertools
import random
import re
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Puzzle:
    kind: str
    level: int
    question: str
    answer: str
    check: Callable[[str], bool] = field(repr=False)


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.lower())


def _number_check(answer: int) -> Callable[[str], bool]:
    def check(text: str) -> bool:
        found = re.findall(r"-?\d[\d,]*", text)
        return bool(found) and int(found[-1].replace(",", "")) == answer
    return check


def primes_sum(rng: random.Random, level: int) -> Puzzle:
    n = rng.randint(30, 60) * level ** 2
    total = sum(i for i in range(2, n) if not any(i % p == 0 for p in range(2, int(i ** 0.5) + 1)))
    return Puzzle("number", level, f"What is the sum of all prime numbers below {n}?", str(total),
                  _number_check(total))


def sequence(rng: random.Random, level: int) -> Puzzle:
    a, d = rng.randint(1, 9), rng.randint(2, 4 + level)
    shape = rng.choice(["arithmetic", "quadratic", "geometric", "fibonacci"][:1 + min(3, level)])
    if shape == "arithmetic":
        terms = [a + d * i for i in range(7)]
    elif shape == "quadratic":
        terms = [a + d * i * i for i in range(7)]
    elif shape == "geometric":
        terms = [a * (2 + level % 2) ** i for i in range(7)]
    else:
        terms = [a, d]
        while len(terms) < 7:
            terms.append(terms[-1] + terms[-2])
    return Puzzle("sequence", level, f"What number comes next: {', '.join(map(str, terms[:6]))}, ?",
                  str(terms[6]), _number_check(terms[6]))


SENTENCES = [
    "the river remembers every stone", "a quiet mind reads slowly", "seven ships left the harbor at dawn",
    "every question opens a door", "the lamp was brass and the cave was cold", "patience is a kind of map",
    "light travels faster than sound", "the old library smelled of rain", "small steps climb tall mountains",
    "the owl watched the empty road",
]


def caesar(rng: random.Random, level: int) -> Puzzle:
    plain = rng.choice(SENTENCES)
    shift = rng.randint(1, 25)
    secret = "".join(chr((ord(c) - 97 + shift) % 26 + 97) if c.isalpha() else c for c in plain)
    hint = f" (each letter was shifted by the same amount; the shift is {shift})" if level <= 1 else \
        " (each letter was shifted forward in the alphabet by the same secret amount)"
    return Puzzle("cipher", level, f"Decode this message{hint}: {secret}", plain,
                  lambda text: _norm(plain) in _norm(text))


def knights(rng: random.Random, level: int) -> Puzzle:
    """Knights always tell the truth, knaves always lie; exactly one assignment fits what they say."""
    names = ["A", "B", "C", "D"][: 2 + min(2, (level + 1) // 2)]
    for _ in range(200):
        truth = {n: rng.random() < 0.5 for n in names}
        claims = []
        for speaker in names:
            other = rng.choice([n for n in names if n != speaker])
            form = rng.choice(["is", "same", "different"])
            claims.append((speaker, other, form))

        def holds(world, other_, form_, speaker_):
            if form_ == "is":
                return world[other_]
            same = world[other_] == world[speaker_]
            return same if form_ == "same" else not same

        fits = [dict(zip(names, values)) for values in itertools.product([True, False], repeat=len(names))
                if all(holds(dict(zip(names, values)), o, f, s) == dict(zip(names, values))[s]
                       for s, o, f in claims)]
        if len(fits) == 1 and fits[0] == truth:
            break
    else:  # pragma: no cover - 200 tries always find one in practice
        return sequence(rng, level)
    said = {"is": "{o} is a knight.", "same": "{o} and I are the same kind.", "different": "{o} and I are different kinds."}
    lines = "\n".join(f"{s} says: \"{said[f].format(o=o)}\"" for s, o, f in claims)
    answer = " ".join(f"{n}={'knight' if truth[n] else 'knave'}" for n in names)

    def check(text: str) -> bool:
        lowered = text.lower()
        for n in names:
            m = re.search(rf"\b{n.lower()}\s*(?:=|:|is|是)\s*(?:a\s+)?(knight|knave|騎士|無賴|恶棍|惡棍)", lowered)
            if not m or (m.group(1) in ("knight", "騎士")) != truth[n]:
                return False
        return True
    return Puzzle("logic", level, "On an island, knights always tell the truth and knaves always lie.\n"
                  f"{lines}\nWho is a knight and who is a knave? Answer like: A=knight B=knave ...", answer, check)


def sudoku4(rng: random.Random, level: int) -> Puzzle:
    """A 4x4 sudoku (digits 1-4 in each row, column and 2x2 box) with exactly one solution."""
    base = [[1, 2, 3, 4], [3, 4, 1, 2], [2, 1, 4, 3], [4, 3, 2, 1]]
    digits = rng.sample([1, 2, 3, 4], 4)
    grid = [[digits[v - 1] for v in row] for row in base]
    if rng.random() < 0.5:
        grid = [list(r) for r in zip(*grid)]
    if rng.random() < 0.5:
        grid = [grid[1], grid[0], grid[3], grid[2]]
    solution = "".join(str(v) for row in grid for v in row)

    def solutions(cells: list[int]) -> int:
        if 0 not in cells:
            return 1
        i = cells.index(0)
        r, c = divmod(i, 4)
        count = 0
        for v in range(1, 5):
            box = [cells[(r // 2 * 2 + dr) * 4 + c // 2 * 2 + dc] for dr in (0, 1) for dc in (0, 1)]
            if v not in cells[r * 4:r * 4 + 4] and v not in cells[c::4] and v not in box:
                cells[i] = v
                count += solutions(cells)
                cells[i] = 0
                if count > 1:
                    break
        return count

    cells = [int(ch) for ch in solution]
    for i in rng.sample(range(16), 16):
        if sum(1 for v in cells if v == 0) >= 6 + 2 * level:
            break
        keep, cells[i] = cells[i], 0
        if solutions(list(cells)) != 1:
            cells[i] = keep
    shown = "\n".join(" ".join(str(v) if v else "." for v in cells[r * 4:r * 4 + 4]) for r in range(4))
    return Puzzle("sudoku", level, "Fill this 4x4 sudoku: digits 1-4, each once in every row, column and 2x2 box "
                  f"(. is empty).\n{shown}\nAnswer with the 16 digits row by row.", solution,
                  lambda text: re.sub(r"\D", "", text)[-16:] == solution)


MAKERS = {"number": primes_sum, "sequence": sequence, "cipher": caesar, "logic": knights, "sudoku": sudoku4}


def make(rng: random.Random, kind: str | None = None, level: int = 1) -> Puzzle:
    kind = kind or rng.choice(sorted(MAKERS))
    return MAKERS[kind](rng, max(1, min(5, level)))
