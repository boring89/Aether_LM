"""Tunes Aether writes (M31): a forgiving ABC reader, a small synth, and plain facts to listen back with.

ABC notation is text a 9B model can write: a few header lines and one line of letters per phrase. Only
a subset is read, the part such a model writes reliably:

* header fields ``X: T: M: L: Q: K:`` (other fields, lyrics and voices are passed over; inline
  ``[K:..] [L:..] [M:..]`` work mid-tune; a ``Q:`` after the first note is ignored, one tempo per tune);
* keys on any tonic with ``#``/``b`` and a mode (major, minor ``m``, dorian, mixolydian, lydian,
  phrygian, locrian), each with its key signature;
* notes ``A-G a-g`` with ``,`` and ``'`` octaves, accidentals ``^ ^^ _ __ =`` that hold to the end of the
  bar for that note (as in ABC), lengths ``2 /2 3/2 / //``, rests ``z x`` and whole-bar rests ``Z``;
* chords ``[CEG]``, broken rhythm ``> <``, triplets and other tuplets ``(3abc``, ties ``-`` (a tied note
  of the same pitch is held on); slurs, decorations, grace notes and chord names in quotes are passed
  over without counting as mistakes;
* bar lines ``| || |] [| :| |: ::``. Repeats are PLAYED: ``|: ... :|`` sounds twice, and with first and
  second endings (``[1``/``|1`` and ``[2``) the second time skips the first ending. One level only; a
  ``:|`` with no ``|:`` goes back to the start or to the end of the last repeat, as in ABC.

What it does not understand it skips (a word like "Hello" or an unquoted "Am" is skipped whole, so its
note letters are not played), and ``Tune.skipped`` counts the runs of characters it skipped, so
a caller can tell a clean tune from a mangled one. Music is capped at 90 seconds and 1500 notes.

Beats are quarter notes throughout; ``tempo`` is quarter notes per minute.

``render`` plays the events with a pure-Python synth (the standard library only: the project has no
numpy) into a mono 16-bit WAV: a few harmonics with a fast attack and an exponential decay, the upper
ones dying sooner, which sounds like a soft plucked string or a felt piano. Each (pitch, length) is
synthesised once and reused, so a minute of music renders in well under a second on an M2.

``describe`` says what a listener would notice: length, range, key, rhythm, repetition, contour, leaps
and rests, as numbers and one English sentence.
"""

from __future__ import annotations

import math
import re
import wave
from array import array
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

MAX_SECONDS = 90.0
MAX_NOTES = 1500

NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
FIFTHS = {"F": -1, "C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5}  # sharps in the major key on this tonic
MODES = {"": 0, "maj": 0, "ion": 0, "m": -3, "min": -3, "aeo": -3, "mix": -1, "dor": -2, "phr": -4, "lyd": 1,
         "loc": -5}
MODE_NAMES = {0: "major", -3: "minor", -1: "mixolydian", -2: "dorian", -4: "phrygian", 1: "lydian", -5: "locrian"}
SHARP_ORDER, FLAT_ORDER = "FCGDAEB", "BEADGCF"
DECORATIONS = set(".~HLMOPSTuvJR")  # ABC's one-letter decorations: heard as plain notes
QUIET = set(" \t`\\y()")             # layout, slurs, spacers: nothing to play and nothing wrong
MUSIC_LETTERS = set("ABCDEFGabcdefgzxZy") | DECORATIONS  # a word with any other letter is not music


@dataclass(frozen=True)
class Event:
    start: float                 # beats (quarter notes) from the beginning
    length: float                # beats
    pitches: tuple[int, ...]     # MIDI numbers; empty for a rest


@dataclass
class Tune:
    title: str = ""
    meter: str = "4/4"
    bar_beats: float = 4.0
    unit: str = "1/8"
    tempo: float = 120.0         # quarter notes per minute
    key: str = "C major"
    events: list[Event] = field(default_factory=list)
    skipped: int = 0
    truncated: bool = False

    @property
    def seconds(self) -> float:
        end = max((e.start + e.length for e in self.events), default=0.0)
        return end * 60.0 / self.tempo


def note_name(midi: int) -> str:
    """Scientific pitch, middle C = C4 = 60."""
    return f"{NAMES[midi % 12]}{midi // 12 - 1}"


def key_signature(text: str) -> tuple[dict[str, int], str] | None:
    """``"Bb"``, ``"Em"``, ``"D dor"``... -> ({letter: +1/-1}, "Bb major"); None if it is not a key."""
    text = text.strip()
    if text.lower() in ("", "none", "hp"):
        return {}, "C major"
    m = re.match(r"([A-Ga-g])([#b]?)\s*([A-Za-z]*)", text)
    if not m:
        return None
    tonic, accidental, mode = m.group(1).upper(), m.group(2), m.group(3).lower()
    mode = "m" if mode == "m" else mode[:3]
    if mode not in MODES:
        return None
    sharps = FIFTHS[tonic] + {"#": 7, "b": -7, "": 0}[accidental] + MODES[mode]
    sharps = max(-7, min(7, sharps))
    signature = {c: 1 for c in SHARP_ORDER[:sharps]} if sharps > 0 else {c: -1 for c in FLAT_ORDER[:-sharps]}
    return signature, f"{tonic}{accidental} {MODE_NAMES[MODES[mode]]}"


def meter_beats(text: str) -> tuple[str, float] | None:
    text = text.strip()
    if text == "C":
        return "4/4", 4.0
    if text == "C|":
        return "2/2", 4.0
    if text.lower() == "none":
        return "none", 4.0
    m = re.match(r"(\d+)\s*/\s*(\d+)", text)
    if not m or int(m.group(2)) == 0:
        return None
    return f"{m.group(1)}/{m.group(2)}", int(m.group(1)) * 4.0 / int(m.group(2))


def fraction(text: str) -> float | None:
    m = re.match(r"\s*(\d+)(?:\s*/\s*(\d+))?\s*$", text)
    if m and int(m.group(2) or 1) and int(m.group(1)):
        return int(m.group(1)) / int(m.group(2) or 1)
    return None


def length_of(digits: str, slashes: str, below: str) -> float:
    """ABC length suffix -> multiple of the unit: ``2`` 2, ``/2`` and ``/`` 0.5, ``//`` 0.25, ``3/2`` 1.5."""
    num = int(digits) if digits else 1
    if not slashes:
        return float(num)
    den = int(below) if below else 2 ** len(slashes)
    return num / max(1, den)


NOTE = re.compile(r"(\^\^|\^|__|_|=)?([A-Ga-g])([,']*)(\d*)(/*)(\d*)")
REST = re.compile(r"([zx])(\d*)(/*)(\d*)")
BAR = re.compile(r"(:*)(\[\||\|\]|\|\||\|)(:*)\s*(?:\[?([12]))?")
FIELD = re.compile(r"\[([A-Za-z]):([^\]]*)\]")
TUPLET = re.compile(r"\((\d)(?::(\d)?)?(?::(\d)?)?")


class _Reader:
    def __init__(self):
        self.tune = Tune()
        self.unit = None            # unit note length in whole notes; None until M: or the first note
        self.signature: dict[str, int] = {}
        self.bar_accidentals: dict[tuple[str, int], int] = {}
        self.t = 0.0
        self.notes = 0
        self.tempo_set = False
        self.repeat_from, self.repeat_beat = 0, 0.0
        self.ending_from: tuple[int, float] | None = None
        self.tuplet_left, self.tuplet_factor = 0, 1.0
        self.next_factor = 1.0      # from a broken rhythm on the note before
        self.tie: tuple[int, ...] | None = None
        self.done = False

    # ------------------------------------------------------------------ fields

    def field(self, letter: str, value: str) -> None:
        tune = self.tune
        if letter == "T" and not tune.title:
            tune.title = value.strip()[:120]
        elif letter == "M":
            parsed = meter_beats(value)
            if parsed:
                tune.meter, tune.bar_beats = parsed
                if self.unit is None and parsed[0] != "none":
                    num, den = (int(x) for x in parsed[0].split("/"))
                    self.unit = 1 / 16 if num / den < 0.75 else 1 / 8
            else:
                tune.skipped += 1
        elif letter == "L":
            unit = fraction(value)
            if unit:
                self.unit = unit
            else:
                tune.skipped += 1
        elif letter == "Q":
            self.tempo(value)
        elif letter == "K":
            parsed = key_signature(value)
            if parsed:
                self.signature, tune.key = parsed
            else:
                tune.skipped += 1
        # X:, C:, R:, w:, V: and the rest are about the tune, not in it

    def tempo(self, value: str) -> None:
        if self.tempo_set or self.tune.events:
            return  # one tempo per tune
        m = re.search(r"(\d+)\s*/\s*(\d+)\s*=\s*(\d+(?:\.\d+)?)", value)   # "1/4=120", "3/8=80"
        if m and int(m.group(2)):
            bpm, beat = float(m.group(3)), int(m.group(1)) / int(m.group(2))
        else:
            m = re.search(r"(\d+(?:\.\d+)?)", value)                       # "120": quarter notes
            if not m:
                self.tune.skipped += 1
                return
            bpm, beat = float(m.group(1)), 0.25
        self.tune.tempo = max(20.0, min(400.0, bpm * beat / 0.25))
        self.tempo_set = True

    # ------------------------------------------------------------------ events

    @property
    def unit_beats(self) -> float:
        return (self.unit or 1 / 8) * 4

    def pitch(self, accidental: str | None, letter: str, octaves: str) -> int:
        upper = letter.upper()
        octave = (0 if letter.isupper() else 1) + octaves.count("'") - octaves.count(",")
        place = (upper, octave)
        if accidental:
            alter = {"^": 1, "^^": 2, "_": -1, "__": -2, "=": 0}[accidental]
            self.bar_accidentals[place] = alter
        else:
            alter = self.bar_accidentals.get(place, self.signature.get(upper, 0))
        return 60 + 12 * octave + SEMITONE[upper] + alter

    def add(self, pitches: tuple[int, ...], multiple: float) -> None:
        if self.done:
            return
        length = multiple * self.unit_beats * self.next_factor
        self.next_factor = 1.0
        if self.tuplet_left:
            length *= self.tuplet_factor
            self.tuplet_left -= 1
        events = self.tune.events
        if pitches and self.tie == pitches and events and events[-1].pitches == pitches:
            last = events[-1]
            events[-1] = Event(last.start, last.length + length, pitches)  # tied: held on, not struck again
        else:
            if self.notes + len(pitches) > MAX_NOTES or (self.t + length) * 60 / self.tune.tempo > MAX_SECONDS:
                self.stop()
                return
            events.append(Event(round(self.t, 6), round(length, 6), pitches))
            self.notes += len(pitches)
        self.tie = None
        self.t += length

    def broken(self, run: str) -> None:
        events = self.tune.events
        if not events:
            self.tune.skipped += 1
            return
        shorter = 0.5 ** len(run)
        before, after = (2 - shorter, shorter) if run[0] == ">" else (shorter, 2 - shorter)
        last = events[-1]
        longer = last.length * before
        events[-1] = Event(last.start, round(longer, 6), last.pitches)
        self.t += longer - last.length
        self.next_factor = after

    def stop(self) -> None:
        self.done = True
        self.tune.truncated = True

    # ------------------------------------------------------------------ bars and repeats

    def bar(self, left: str, kind: str, right: str, ending: str | None) -> None:
        self.bar_accidentals = {}
        if left:
            self.repeat()
        if right or kind == "||" or kind == "[|" or kind == "|]":
            self.repeat_from, self.repeat_beat = len(self.tune.events), self.t
            self.ending_from = None
        if ending == "1":
            self.ending_from = (len(self.tune.events), self.t)

    def repeat(self) -> None:
        """At ``:|``: play again from the last ``|:`` (or start), up to the first ending if there is one."""
        events = self.tune.events
        stop, stop_beat = self.ending_from or (len(events), self.t)
        shift = self.t - self.repeat_beat
        for event in list(events[self.repeat_from:stop]):
            if self.done:
                break
            if self.notes + len(event.pitches) > MAX_NOTES or \
                    (event.start + shift + event.length) * 60 / self.tune.tempo > MAX_SECONDS:
                self.stop()
                break
            events.append(Event(round(event.start + shift, 6), event.length, event.pitches))
            self.notes += len(event.pitches)
        if not self.done:
            self.t += stop_beat - self.repeat_beat
        self.repeat_from, self.repeat_beat = len(events), self.t
        self.ending_from = None

    # ------------------------------------------------------------------ the body

    def line(self, text: str) -> None:
        text = text.split("%", 1)[0]
        i, n, junk = 0, len(text), False

        def skip_run():
            nonlocal junk
            if not junk:
                self.tune.skipped += 1
            junk = True

        while i < n and not self.done:
            c = text[i]
            if c.isalpha() and (i == 0 or not text[i - 1].isalpha()):
                # a word that cannot be music ("Hello", "Am" without quotes) is skipped whole, so its
                # stray note letters are not played
                word = re.match(r"[A-Za-z]+", text[i:]).group(0)
                if len(word) > 1 and any(ch not in MUSIC_LETTERS for ch in word):
                    skip_run()
                    i += len(word)
                    continue
            if c in "^_=" or c.isalpha() and c.upper() in SEMITONE:
                m = NOTE.match(text, i)
                if m:
                    junk = False
                    pitch = self.pitch(m.group(1), m.group(2), m.group(3))
                    self.add((pitch,), length_of(m.group(4), m.group(5), m.group(6)))
                    i = m.end()
                    continue
            if c in "zx":
                m = REST.match(text, i)
                junk = False
                self.add((), length_of(m.group(2), m.group(3), m.group(4)))
                i = m.end()
                continue
            if c == "Z":
                m = re.match(r"Z(\d*)", text[i:])
                junk = False
                self.add((), int(m.group(1) or 1) * self.tune.bar_beats / self.unit_beats)
                i += m.end()
                continue
            if c == "[":
                f = FIELD.match(text, i)
                if f:
                    self.field(f.group(1).upper(), f.group(2))
                    i = f.end()
                    junk = False
                    continue
                if i + 1 < n and text[i + 1] in "12":
                    self.bar("", "", "", text[i + 1])
                    i += 2
                    junk = False
                    continue
                if i + 1 < n and text[i + 1] == "|":
                    m = BAR.match(text, i)
                    self.bar(m.group(1), m.group(2), m.group(3), m.group(4))
                    i = m.end()
                    junk = False
                    continue
                close = text.find("]", i)
                inner = text[i + 1:close] if close > 0 else ""
                notes = list(NOTE.finditer(inner))
                if notes:
                    pitches = tuple(sorted({self.pitch(x.group(1), x.group(2), x.group(3)) for x in notes}))
                    first = notes[0]
                    multiple = length_of(first.group(4), first.group(5), first.group(6))
                    after = re.match(r"(\d*)(/*)(\d*)", text[close + 1:])
                    multiple *= length_of(after.group(1), after.group(2), after.group(3))
                    junk = False
                    self.add(pitches, multiple)
                    i = close + 1 + after.end()
                    continue
                skip_run()
                i = close + 1 if close > 0 else i + 1
                continue
            if c in "|:":
                m = BAR.match(text, i)
                if m:
                    junk = False
                    self.bar(m.group(1), m.group(2), m.group(3), m.group(4))
                    i = m.end()
                    continue
                if text.startswith("::", i):
                    junk = False
                    self.bar(":", "|", ":", None)
                    i += 2
                    continue
            if c in "<>":
                m = re.match(r"[<]+|[>]+", text[i:])
                junk = False
                self.broken(m.group(0))
                i += m.end()
                continue
            if c == "(" and i + 1 < n and text[i + 1].isdigit():
                m = TUPLET.match(text, i)
                p = int(m.group(1))
                if p >= 2:
                    q = int(m.group(2)) if m.group(2) else (3 if p in (2, 4, 8) else 2)
                    self.tuplet_left, self.tuplet_factor = int(m.group(3)) if m.group(3) else p, q / p
                junk = False
                i = m.end()
                continue
            if c == "-":
                events = self.tune.events
                self.tie = events[-1].pitches if events and events[-1].pitches else None
                i += 1
                continue
            if c == '"':
                close = text.find('"', i + 1)
                i = close + 1 if close > 0 else n
                continue
            if c in "!+":
                close = text.find(c, i + 1)
                i = close + 1 if close > 0 else n
                continue
            if c == "{":
                close = text.find("}", i + 1)
                i = close + 1 if close > 0 else n
                continue
            if c in QUIET or c in DECORATIONS or c in ")]":
                i += 1
                if c in " \t":
                    junk = False
                continue
            skip_run()
            i += 1


def parse(text: str) -> Tune:
    """Read an ABC tune (forgivingly): its events, title, key, meter and tempo, and how much was skipped."""
    reader = _Reader()
    for raw in (text or "").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line or line.startswith("%"):
            continue
        field_line = re.match(r"([A-Za-z]):(?!\|)(.*)", line)  # "G:|" in the body is a note and a repeat
        if field_line:
            reader.field(field_line.group(1), field_line.group(2).split("%", 1)[0])  # w:, m: are not W:, M:
            continue
        reader.line(line)
        if reader.done:
            break
    return reader.tune


# ---------------------------------------------------------------------------------------------- synth

HARMONICS = ((1, 1.0, 1.0), (2, 0.42, 0.55), (3, 0.2, 0.35), (4, 0.09, 0.25), (5, 0.04, 0.18))
# (multiple, amplitude, decay-time factor): higher partials are quieter and die sooner, as in a plucked
# string; the result is soft and round rather than bright.
ATTACK, RELEASE = 0.006, 0.08  # seconds: long enough that nothing clicks, short enough to stay crisp


def _tone(midi: int, seconds: float, rate: int) -> array:
    """One note: harmonics under an exponential decay, a short linear attack, and a release tail."""
    freq = 440.0 * 2 ** ((midi - 69) / 12)
    tau = max(0.25, min(2.5, 1.4 * (261.6 / freq) ** 0.5))  # low notes ring longer
    held = int(seconds * rate)
    total = held + int(RELEASE * rate)
    out = array("d", bytes(8 * total))
    nyquist = rate / 2
    for multiple, amplitude, decay in HARMONICS:
        f = freq * multiple
        if f >= nyquist * 0.9:
            break
        # a rotating phasor and a per-sample decay factor: two multiplications per sample, no sin/exp
        step = 2 * math.pi * f / rate
        c, s = math.cos(step), math.sin(step)
        k = math.exp(-1 / (tau * decay * rate))
        re_, im, gain = 1.0, 0.0, amplitude
        for i in range(total):
            out[i] += im * gain
            re_, im = re_ * c - im * s, re_ * s + im * c
            gain *= k
            if gain < 1e-4:
                break
    attack = max(1, int(ATTACK * rate))
    for i in range(min(attack, total)):
        out[i] *= i / attack
    tail = total - held
    for j in range(tail):
        out[held + j] *= 1 - j / tail
    return out


def render(events: list[Event], out_path: str | Path, tempo: float = 120.0, sample_rate: int = 22050) -> dict:
    """Play the events into a mono 16-bit WAV; chords are mixed, then the whole is normalised to -1 dBFS.

    Returns ``{"path", "seconds", "samples"}``."""
    rate = int(sample_rate)
    per_beat = 60.0 / max(1e-6, tempo)
    end = max((e.start + e.length for e in events), default=0.0) * per_beat
    mix = array("d", bytes(8 * (int((end + RELEASE) * rate) + 2)))
    cache: dict[tuple[int, int], array] = {}
    for event in events:
        if not event.pitches:
            continue
        seconds = event.length * per_beat
        start = int(event.start * per_beat * rate)
        voices = len(event.pitches)
        for pitch in event.pitches:
            key = (pitch, int(seconds * 1000))
            tone = cache.get(key)
            if tone is None:
                tone = cache[key] = _tone(pitch, seconds, rate)
            stop = min(len(mix), start + len(tone))
            # chord notes a little softer each, so a triad is not three times as loud as a melody
            weight = 1.0 / math.sqrt(voices)
            mix[start:stop] = array("d", [a + b * weight for a, b in zip(mix[start:stop], tone)])
    peak = max(max(mix, default=0.0), -min(mix, default=0.0))
    scale = 0.89 * 32767 / peak if peak > 0 else 0.0
    pcm = array("h", [int(x * scale) for x in mix])
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return {"path": str(out_path), "seconds": round(len(pcm) / rate, 3), "samples": len(pcm)}


# ---------------------------------------------------------------------------------------------- listening back

# Krumhansl & Kessler's key profiles: how well each pitch class fits a major / minor key on C
MAJOR_PROFILE = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
MINOR_PROFILE = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)
INTERVALS = ["unison", "minor second", "major second", "minor third", "major third", "fourth", "tritone",
             "fifth", "minor sixth", "major sixth", "minor seventh", "major seventh", "octave"]


def _correlation(a, b) -> float:
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return num / den if den else 0.0


def estimate_key(events: list[Event]) -> tuple[str, float]:
    """The best-fitting major or minor key for the time each pitch class sounds, and how well it fits."""
    weight = [0.0] * 12
    for e in events:
        for p in e.pitches:
            weight[p % 12] += e.length
    if not any(weight):
        return "none", 0.0
    best = ("C major", -2.0)
    for tonic in range(12):
        for profile, mode in ((MAJOR_PROFILE, "major"), (MINOR_PROFILE, "minor")):
            rotated = [profile[(pc - tonic) % 12] for pc in range(12)]
            r = _correlation(weight, rotated)
            if r > best[1]:
                best = (f"{NAMES[tonic]} {mode}", r)
    return best[0], round(best[1], 2)


def _interval_name(semitones: int) -> str:
    s = abs(semitones)
    if s <= 12:
        return INTERVALS[s]
    return f"{INTERVALS[s - 12]} plus an octave" if s < 24 else f"{s} semitones"


def _contour(melody: list[int]) -> str:
    if len(melody) < 4:
        return "too short to have a shape"
    quarters = [melody[i * len(melody) // 4:(i + 1) * len(melody) // 4] for i in range(4)]
    means = [sum(q) / len(q) for q in quarters if q]
    words = []
    for a, b in zip(means, means[1:]):
        word = "rises" if b - a > 1.5 else "falls" if a - b > 1.5 else "stays"
        if not words or words[-1] != word:
            words.append(word)
    if words == ["stays"]:
        return "stays around one height"
    return " then ".join(words)


def describe(events: list[Event], tempo: float = 120.0, bar_beats: float = 4.0) -> dict:
    """Plain facts about a tune, the way a listener would notice them, plus a one-line ``summary``."""
    notes = [e for e in events if e.pitches]
    rests = [e for e in events if not e.pitches]
    end = max((e.start + e.length for e in events), default=0.0)
    seconds = round(end * 60 / max(1e-6, tempo), 1)
    if not notes:
        return {"seconds": seconds, "notes": 0, "summary": "Silence: no notes at all."}
    pitches = [p for e in notes for p in e.pitches]
    melody = [max(e.pitches) for e in notes]  # the top line is what the ear follows
    key, fit = estimate_key(notes)

    lengths = Counter(round(e.length, 3) for e in notes)
    common, common_count = lengths.most_common(1)[0]
    variety = "even" if len(lengths) == 1 else "a little varied" if len(lengths) <= 2 or \
        common_count / len(notes) > 0.75 else "varied"

    # repetition: whole bars heard before, and four-note shapes (intervals and rhythm) heard before
    bars: dict[int, list] = {}
    for e in events:
        index = int(e.start // bar_beats + 1e-9)
        bars.setdefault(index, []).append((round(e.start - index * bar_beats, 3), round(e.length, 3), e.pitches))
    seen, repeated_bars = set(), 0
    for index in sorted(bars):
        shape = tuple(bars[index])
        if any(p for _, _, p in shape):
            repeated_bars += shape in seen
            seen.add(shape)
    motifs = Counter(tuple(melody[i + j + 1] - melody[i + j] for j in range(3)) +
                     tuple(round(notes[i + j].length, 3) for j in range(4)) for i in range(len(melody) - 3))
    motif_total = max(1, len(melody) - 3)
    repeated_motifs = sum(count for count in motifs.values() if count > 1)

    steps = [b - a for a, b in zip(melody, melody[1:])]
    ups, downs, same = sum(s > 0 for s in steps), sum(s < 0 for s in steps), sum(s == 0 for s in steps)
    leap_at = max(range(len(steps)), key=lambda i: abs(steps[i]), default=None)
    leap = {"semitones": steps[leap_at], "interval": _interval_name(steps[leap_at]),
            "from": note_name(melody[leap_at]), "to": note_name(melody[leap_at + 1])} if leap_at is not None else None
    rest_beats = sum(e.length for e in rests)
    chords = sum(len(e.pitches) > 1 for e in notes)

    facts = {
        "seconds": seconds, "beats": round(end, 2), "bars": len(bars), "notes": len(pitches), "events": len(notes),
        "chords": chords, "lowest": note_name(min(pitches)), "highest": note_name(max(pitches)),
        "range_semitones": max(pitches) - min(pitches), "key": key, "key_fit": fit,
        "lengths": {f"{k:g}": v for k, v in sorted(lengths.items())}, "most_common_length": common,
        "rhythm": variety, "repeated_bars": repeated_bars, "bars_with_notes": len(seen) + repeated_bars,
        "repeated_motif_share": round(repeated_motifs / motif_total, 2), "contour": _contour(melody),
        "steps_up": ups, "steps_down": downs, "repeated_notes": same,
        "stepwise_share": round(sum(abs(s) <= 2 for s in steps) / max(1, len(steps)), 2),
        "longest_leap": leap, "rests": len(rests), "rest_share": round(rest_beats / end, 2) if end else 0.0,
    }
    article = "an" if leap and leap["interval"][0] in "aeiou" else "a"
    leap_text = f"; its widest leap is {article} {leap['interval']} ({leap['from']} to {leap['to']})" if leap and \
        abs(leap["semitones"]) > 2 else "; it moves only by step"
    rest_text = f", with {len(rests)} rest{'s' * (len(rests) != 1)}" if rests else ", with no rests"
    repeat_text = (f"{repeated_bars} of {facts['bars_with_notes']} bars repeat an earlier bar"
                   if repeated_bars else "no bar repeats exactly")
    facts["summary"] = (
        f"{seconds:g} s, {len(pitches)} notes{f' ({chords} chords)' if chords else ''} from "
        f"{facts['lowest']} to {facts['highest']}, sounds like {key} (fit {fit:.2f}); rhythm {variety}"
        f"{rest_text}; the melody {facts['contour']}{leap_text}; {repeat_text}, and "
        f"{facts['repeated_motif_share']:.0%} of its four-note shapes come back.")
    return facts
