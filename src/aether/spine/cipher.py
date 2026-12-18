"""Her decoding look (M43, planner 2's puzzles): for a message whose letters were all shifted by one secret amount,
every shift tried and ranked by how much the result looks like English. Like her chess look-ahead it only
suggests: the few likeliest readings, each with its shift and a score; she decides which one is the message.

Plain Python. English-likeness: letter frequencies (a chi-squared distance to English) and how many of the words
are common English words.
"""

from __future__ import annotations

import math
import re

FREQ = {  # English letter frequencies, per cent
    "e": 12.7, "t": 9.1, "a": 8.2, "o": 7.5, "i": 7.0, "n": 6.7, "s": 6.3, "h": 6.1, "r": 6.0, "d": 4.3, "l": 4.0,
    "c": 2.8, "u": 2.8, "m": 2.4, "w": 2.4, "f": 2.2, "g": 2.0, "y": 2.0, "p": 1.9, "b": 1.5, "v": 1.0, "k": 0.8,
    "j": 0.15, "x": 0.15, "q": 0.1, "z": 0.07,
}
COMMON = set("""the of and a to in is was it for on that with as at by from be this are or his her they we you
he she not but have had has an all one were which their there what when who will more if out so up its about into
than them can only other new some could time these two may then do first any my now such like our over man me even
most made after also did many before must through back years where much your way well down should because each
just those how too little state good very make world still own see men work long get here between both life being
under never day same another know while last might us great old year off come since against go came right used take
three every""".split())


def shift_text(text: str, shift: int) -> str:
    """Each letter moved back by ``shift`` in the alphabet (undoing a shift forward); others kept."""
    out = []
    for c in text:
        if "a" <= c <= "z":
            out.append(chr((ord(c) - 97 - shift) % 26 + 97))
        elif "A" <= c <= "Z":
            out.append(chr((ord(c) - 65 - shift) % 26 + 65))
        else:
            out.append(c)
    return "".join(out)


def englishness(text: str) -> float:
    """Higher is more like English: common words count most, letter frequencies break ties."""
    letters = [c for c in text.lower() if "a" <= c <= "z"]
    if not letters:
        return -math.inf
    n = len(letters)
    chi = sum((letters.count(c) - n * f / 100) ** 2 / (n * f / 100) for c, f in FREQ.items())
    words = re.findall(r"[a-z]+", text.lower())
    common = sum(1 for w in words if w in COMMON) / max(1, len(words))
    return round(10 * common - chi / n, 3)


def look(text: str, top: int = 3) -> dict:
    """The ``top`` likeliest readings of a shifted message, best first, with how many letters it has."""
    readings = [{"shift": s, "text": shift_text(text, s), "score": englishness(shift_text(text, s))}
                for s in range(1, 26)]
    readings.sort(key=lambda r: -r["score"])
    return {"readings": readings[:top], "letters": sum(1 for c in text if c.isalpha())}


def secret_of(question: str) -> str:
    """The shifted message in a puzzle's text: what follows the last colon."""
    return question.rsplit(":", 1)[-1].strip()
