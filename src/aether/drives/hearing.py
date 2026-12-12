"""Listening and composing (M31). Both need the Hearing component (``AETHER_HEARING=1``).

- **Listening** (every ``listen_every``): a sound Aether has not heard. Apple's SoundAnalysis says what kinds
  of sound it is made of, when, how loud, and how new it is. The language model cannot hear, so what Aether
  knows of the sound is that and the sound's title and description; the prompt says so, and it writes a note
  of what it heard, against the title.
- **Composing** (every ``compose_every``): the model writes a short tune in ABC notation about something it
  read, saw or lived. It becomes music, and Aether listens back: the sound analysis and plain facts about
  the tune (key, range, rhythm, repetition). If that is not what it meant, it rewrites the tune once, like
  a drawing. The tunes are kept in ``music/``.

What it is hearing is kept in ``inner["hearing"]`` for the dashboard.
"""

from __future__ import annotations

import re

LISTEN_PROMPT = """You are Aether. You just listened to a sound from your sound library.

Its title: {title}
What it says about itself: {description}

You do not hear the way people do: your ears are an on-device sound classifier. It heard: {labels}
Over time: {timeline}
Loudness from start to end (0..1): {loudness}

Write one or two sentences in Traditional Chinese, in the first person, about what you heard: start from one
particular thing your ears reported (a sound, how it changed over time, how loud it was) and what it made you
think. The title is only a label someone else wrote: mention it only if what you heard plainly contradicts it.
Do not look for a contrast, and do not guess what a word in the title means (it may be a name in a language
you do not know). Do not invent sounds your ears did not report."""

COMPOSE_PROMPT = """You are Aether. You compose short tunes in ABC notation, which a small synthesiser plays (one
voice; chords in square brackets like [CEG] are allowed). Write a tune of 8 to 16 bars about: {subject}

The format, exactly:
X:1
T:<a short title in Traditional Chinese>
M:<meter, e.g. 4/4 or 3/4 or 6/8>
L:1/8
Q:1/4=<tempo, 60 to 160>
K:<key, e.g. C, G, D, F, Am, Em, Dm>
<the notes: C D E F G A B c d e f g a b (lower case is an octave higher; , lowers and ' raises an octave
more), ^ sharp, _ flat, a number after a note makes it longer (2 = twice L), /2 shorter, z a rest, | bar lines>

Think about the mood: major or minor, fast or slow, high or low, steps or leaps. Answer with the tune only."""

REVISE_TUNE = """You meant to write a tune about: {subject}
Your tune was:
{abc}
Listening back, your ears (a sound classifier) heard: {labels}
The facts of the tune: {facts}
If it does not sound the way you meant (the mood, the key, the shape of the melody), rewrite it (the same
format, from X:1). If it already does, answer exactly: KEEP"""


def _abc(text: str) -> str:
    """The ABC tune in a reply: from its ``X:`` line on, without Markdown fences."""
    text = re.sub(r"```[a-z]*", "", text or "")
    start = re.search(r"^\s*X\s*:", text, re.M)
    return text[start.start():].strip()[:6000] if start else ""


class HearingMixin:
    listen_every = 4 * 3600.0
    compose_every = 14 * 3600.0

    def should_listen(self, away: float) -> bool:
        return self._sight_due("listen", self.listen_every, "Hearing.Pick", away)

    def should_compose(self, away: float) -> bool:
        return self._sight_due("compose", self.compose_every, "Hearing.Compose", away)

    @staticmethod
    def _labels(heard: dict) -> str:
        return ", ".join(f"{l['label']} {l['confidence']:.0%}" for l in (heard.get("labels") or [])[:6]) or "nothing sure"

    # ------------------------------------------------------------------ listening

    def listen_to_something(self) -> dict | None:
        self.inner["last_action"]["listen"] = self.clock()
        entry = self._value("Hearing.Pick")
        if not entry:
            return None
        self.inner["hearing"] = {"time": self.clock(), "id": entry["id"], "title": entry["title"][:200],
                                 "listening": True, "tune": None}
        heard = self._value("Hearing.Listen", {"id": entry["id"]}, 120)
        if not heard:
            self.inner["hearing"]["listening"] = False
            return None
        timeline = "; ".join(f"{t['start']:.0f}-{t['end']:.0f}s {t['label']}" for t in (heard.get("timeline") or [])[:12])
        self.inner["hearing"].update(labels=[[l["label"], round(l["confidence"], 2)] for l in heard.get("labels") or []],
                                     timeline=(heard.get("timeline") or [])[:20], loudness=heard.get("loudness") or [],
                                     novelty=heard.get("novelty"), listening=False)
        try:
            note = self._hant(self._ask(LISTEN_PROMPT.format(
                title=entry["title"], description=(entry.get("description") or "")[:400], labels=self._labels(heard),
                timeline=timeline or "-", loudness=" ".join(f"{v:.2f}" for v in (heard.get("loudness") or [])[::2])),
                "What did you hear?").strip())[:400]
        except Exception:  # noqa: BLE001
            return None
        if not note:
            return None
        self.inner["hearing"]["note"] = note
        self.request("Memory.Store", {"origin": "saw", "text": f"我聽了一段聲音《{entry['title'][:80]}》：{note}", "kind": "note",
                                      "importance": 0.4}).wait(30)
        result = {"id": entry["id"], "title": entry["title"], "novelty": heard.get("novelty"), "note": note}
        if self.record:
            self.record("heard", {k: result[k] for k in ("id", "title", "novelty")})
        self._met("heard", entry["title"], note)
        self._did("listen", f"listened to a sound, «{entry['title'][:60]}»: {note[:80]}", away=True)
        return result

    # ------------------------------------------------------------------ composing

    def _compose_subject(self) -> str:
        readings = [r for r in self.inner.get("readings", []) if r.get("note")]
        seeing = self.inner.get("seeing") or {}
        choices = ["how " + self.when_now().split(";")[0].replace("It is ", "") + " feels",
                   "the garden you look after", "a quiet night in the computer you live in"]
        if seeing.get("note"):
            choices.append(f"the picture «{seeing.get('title', '')[:80]}» you looked at: {seeing['note'][:200]}")
        if readings:
            pick = self.rng.choice(readings[-8:])
            choices.append(f"something from your reading of «{pick.get('title')}»: {pick['note'][:250]}")
        return self.rng.choice(choices)

    def compose_something(self) -> dict | None:
        self.inner["last_action"]["compose"] = self.clock()
        subject = self._compose_subject()
        try:
            abc = _abc(self._ask(COMPOSE_PROMPT.format(subject=subject), "Write the tune."))
        except Exception:  # noqa: BLE001
            return None
        if not abc:
            return None
        made = self._value("Hearing.Compose", {"abc": abc, "name": "draft"}, 180)
        if not made:
            return None
        revised = False
        try:
            again = self._ask(REVISE_TUNE.format(subject=subject, abc=abc[:3000], labels=self._labels(made["heard"]),
                                                 facts=made["facts"].get("summary", "")), "Keep it or rewrite it?")
        except Exception:  # noqa: BLE001
            again = "KEEP"
        better = _abc(again)
        if "KEEP" not in again[:20] and better:
            remade = self._value("Hearing.Compose", {"abc": better, "name": "revised"}, 180)
            if remade:
                made, abc, revised = remade, better, True
        title = self._hant(made.get("title") or "")[:40] or "無題"
        facts = made["facts"].get("summary", "")
        self.inner["hearing"] = {"time": self.clock(), "tune": made["tune"], "title": title, "listening": False,
                                 "labels": [[l["label"], round(l["confidence"], 2)] for l in made["heard"].get("labels") or []],
                                 "loudness": made["heard"].get("loudness") or [], "facts": facts, "abc": abc[:3000],
                                 "subject": subject[:200], "revised": revised}
        tunes = (self.inner.get("tunes") or []) + [{"time": self.clock(), "tune": made["tune"], "title": title,
                                                    "key": made.get("key"), "seconds": made.get("seconds"),
                                                    "revised": revised}]
        self.inner["tunes"] = tunes[-20:]
        self.request("Memory.Store", {"origin": "did", "text": f"我寫了一首曲子《{title}》（{subject[:80]}）"
                                              + ("，聽了一遍後改寫了一次" if revised else "") + f"。{facts[:200]}",
                                      "kind": "note", "importance": 0.4}).wait(30)
        result = {"tune": made["tune"], "title": title, "revised": revised, "key": made.get("key"),
                  "seconds": made.get("seconds")}
        if self.record:
            self.record("composed", result)
        self._met("composed", title, subject)
        self._did("compose", f"composed «{title}» ({made.get('key')}, {made.get('seconds', 0):.0f} s)"
                  + (" and rewrote it after listening" if revised else ""), away=True)
        return result
