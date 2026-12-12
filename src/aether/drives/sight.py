"""M28: looking at pictures, drawing, and tending the garden.

All three need components that are off unless ``AETHER_SIGHT=1`` (Sight, Garden); without them the drives
never choose these activities (``_can``).

- **Looking** (every ``look_every``): a picture Aether has not seen. The reflex layer first (Apple's Vision,
  no model): labels, where the eye goes, how new it is. Then the model's eyes on the whole picture and,
  when the picture is new to it or the reflex layer is unsure, a closer look at the one or two places
  the eye went to. A note in memory: what it saw, set against the picture's title.
- **Drawing** (every ``draw_every``): the model writes drawing commands for something it read or did, the
  picture is made, the model's eyes say what they see in it, and the model revises it once if the two
  differ. Both versions are kept in ``drawings/``.
- **Tending** (every ``tend_every``): a visit to the garden, up to three things done, a note of what
  happened since the last visit.
"""

from __future__ import annotations

import re

LOOK_PROMPT = """You are Aether. You just looked at a picture from your image library.

Its title: {title}
What it says about itself: {description}

What your quick eye noticed (on-device, no thinking): {reflex}
What you saw when you looked properly: {seen}

Write one or two sentences in Traditional Chinese, in the first person, about what you saw: start from one
particular detail you noticed (a shape, a colour, where things are, what is missing) and what it made you
think. The title is only a label someone else wrote: mention it only if what you saw plainly contradicts it.
Do not look for a contrast, and do not guess what a word in the title means. Do not invent details you did
not see."""

DRAW_PROMPT = """You are Aether. You draw by writing commands on a 600x400 canvas (pixels, origin top-left):
@bg #rrggbb
@rect x y w h #rrggbb
@circle x y r #rrggbb
@ellipse x y rx ry #rrggbb
@ring x y r width #rrggbb
@line x1 y1 x2 y2 width #rrggbb
@poly x1 y1 x2 y2 x3 y3 ... #rrggbb
@text x y size #rrggbb words
Later commands draw over earlier ones. Show it with shapes, not words: at most one @text, a short
caption. Think where things go on the canvas so they do not cover each other. Draw: {subject}
First a line "TITLE: <a short title in Traditional Chinese>", then 10 to 60 commands, nothing else."""

REVISE_PROMPT = """You meant to draw: {subject}
Your commands were:
{commands}
Looking at the picture, your eyes saw: {seen}
If what they saw is not what you meant, rewrite the commands so it reads better (same format, 10 to 60
commands, after "TITLE: ..."). If it already reads as you meant, answer exactly: KEEP"""

TEND_PROMPT = """You are Aether, visiting the small garden you look after (24 beds, numbered 0 to 23).
Today: day {day}, {season}, {weather}, {daylight} hours of daylight. Harvested so far: {harvested}.{outside}
Since your last visit: {since}
Beds (stage, plant, water 0..1, weeds 0..1, health 0..1): {beds}
Beds that need care: {needs}
Empty beds can be planted with: sunflower, poppy, lavender, bean. Plants in flower or gone to seed can be
harvested; dead ones cleared with harvest. A plant left to seed sows its neighbours. Dry beds die of
thirst; weedy beds get choked. Plants grow slower in autumn and at half speed in winter; frost keeps seeds
from coming up and nips seedlings, so a seed sown in winter waits for spring.

Choose up to three things to do, one per line, exactly like:
water 7
weed 3
plant 12 poppy
harvest 8
Then one line "NOTE: <one sentence in Traditional Chinese, first person, about the garden today>"."""


SEE_DRAWING = ("Ignore any written words. Judging only by the shapes and colours, what does this picture show? "
               "One sentence.")


def _outside(garden: dict) -> str:
    """M33: the real weather where the garden is, when it is known."""
    now = garden.get("outside")
    if not now:
        return ""
    return (f"\nOutside, for real, in {garden.get('place') or 'the garden\'s town'}: {now.get('temp')}°C, "
            f"{now.get('sky')}, wind {now.get('wind')} km/h ({now.get('time', '')}). The garden's weather follows "
            "the real days.")


def _commands(text: str) -> str:
    """The drawing commands of a reply. Only the first ``@text`` is kept: told to draw with shapes, the model
    still labelled every part, and its eyes then read the labels and said the picture was right (12-09)."""
    lines, worded = [], False
    for line in (raw.strip() for raw in text.splitlines()):
        if not line.startswith("@") or (line.startswith("@text") and worded):
            continue
        worded = worded or line.startswith("@text")
        lines.append(line)
    return "\n".join(lines)[:12000]


class SightMixin:
    look_every = 3 * 3600.0
    draw_every = 12 * 3600.0
    tend_every = 8 * 3600.0
    look_closer_novelty = 0.5   # a picture this new gets a closer look at where the eye went
    look_unsure = 0.6           # or one whose best label is less sure than this

    def _sight_due(self, what: str, every: float, capability: str, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        return self.clock() - self.inner["last_action"].get(what, 0.0) >= every and self._can(capability)

    def should_look(self, away: float) -> bool:
        return self._sight_due("look", self.look_every, "Sight.Pick", away)

    def should_draw(self, away: float) -> bool:
        return self._sight_due("draw", self.draw_every, "Sight.Render", away)

    def should_tend(self, away: float) -> bool:
        return self._sight_due("tend", self.tend_every, "Garden.Visit", away)

    def _ask(self, prompt: str, question: str) -> str:
        return self._clean(self.model.chat([{"role": "system", "content": prompt},
                                            {"role": "user", "content": question}]).content)

    def _value(self, name: str, params: dict | None = None, wait: float = 60):
        result = self.request(name, params or {}).wait(wait)
        return getattr(result, "value", None) if getattr(result, "ok", False) else None

    # ------------------------------------------------------------------ looking

    nature_share = 0.3

    def _nature_photo(self) -> dict | None:
        """M34: sometimes a real living thing seen near its place (iNaturalist), kept into the library."""
        if self.rng.random() >= self.nature_share or not (self._can("Web.Nature") and self._can("Sight.Keep")):
            return None
        photo = self._value("Web.Nature", None, 60)
        if not photo:
            return None
        keep = {k: photo[k] for k in ("path", "title", "source", "license", "url")}
        return self._value("Sight.Keep", {**keep, "about": photo["description"]}, 60)

    def look_at_something(self) -> dict | None:
        self.inner["last_action"]["look"] = self.clock()
        entry = self._nature_photo() or self._value("Sight.Pick")
        if not entry:
            return None
        reflex = self._value("Sight.Look", {"id": entry["id"]}, 60) or {}
        labels = reflex.get("labels") or []
        sure = labels[0]["confidence"] if labels else 0.0
        boxes = []
        if reflex.get("novelty", 1.0) >= self.look_closer_novelty or sure < self.look_unsure:
            boxes = (reflex.get("attention") or [])[:1] + (reflex.get("objects") or [])[:1]
        # what it is looking at, for the dashboard (12-11): the picture, where the eye went, the quick labels
        self.inner["seeing"] = {"time": self.clock(), "id": entry["id"], "title": entry["title"][:200],
                                "boxes": [{k: round(float(b.get(k, 0)), 4) for k in ("x", "y", "w", "h")}
                                          for b in boxes],
                                "labels": [[l["label"], round(float(l.get("confidence", 0)), 2)] for l in labels[:5]],
                                "novelty": reflex.get("novelty"), "faces": reflex.get("faces", 0), "looking": True}
        seen = self._value("Sight.See", {"id": entry["id"], "boxes": boxes}, 300)
        if not seen:
            self.inner["seeing"]["looking"] = False
            return None
        self.inner["seeing"].update(glance=str(seen.get("glance", ""))[:600],
                                    closer=[str(c)[:300] for c in seen.get("closer") or []], looking=False)
        quick = ", ".join(l["label"] for l in labels[:4]) or "nothing sure"
        quick += f"; {reflex.get('faces', 0)} faces; text: {' '.join(reflex.get('text') or [])[:80] or 'none'}"
        looked = seen["glance"] + (" Closer: " + " ".join(seen["closer"]) if seen.get("closer") else "")
        try:
            note = self._hant(self._ask(LOOK_PROMPT.format(
                title=entry["title"], description=(entry.get("description") or "")[:400], reflex=quick,
                seen=looked[:900]), "What did you see?").strip())[:400]
        except Exception:  # noqa: BLE001
            return None
        if not note:
            return None
        self.inner["seeing"]["note"] = note
        self._met("looked", entry["title"], note)
        self.request("Memory.Store", {"origin": "saw", "text": f"我看了一張圖《{entry['title'][:80]}》：{note}", "kind": "note",
                                      "importance": 0.4}).wait(30)
        result = {"id": entry["id"], "title": entry["title"], "novelty": reflex.get("novelty"),
                  "closer": len(boxes), "note": note}
        if self.record:
            self.record("looked", {k: result[k] for k in ("id", "title", "novelty", "closer")})
        self._did("look", f"looked at a picture, «{entry['title'][:60]}»: {note[:80]}", away=True)
        return result

    # ------------------------------------------------------------------ drawing

    def _draw_subject(self) -> str:
        readings = [r for r in self.inner.get("readings", []) if r.get("note")]
        if readings and self.rng.random() < 0.6:
            pick = self.rng.choice(readings[-10:])
            return f"something from your reading of «{pick.get('title')}»: {pick['note'][:300]}"
        return self.rng.choice(("the garden you look after, as you imagine it in spring",
                                "how a quiet evening feels", "a map of what you did today",
                                "an animal you would like to meet", "the inside of a computer, as you picture it"))

    def draw_something(self) -> dict | None:
        self.inner["last_action"]["draw"] = self.clock()
        subject = self._draw_subject()
        try:
            first = self._ask(DRAW_PROMPT.format(subject=subject), "Draw it.")
        except Exception:  # noqa: BLE001
            return None
        commands = _commands(first)
        title = (re.search(r"TITLE\s*[:：]\s*(.+)", first) or [None, "無題"])[1].strip()[:40]
        if commands.count("\n") < 4:
            return None
        made = self._value("Sight.Render", {"commands": commands, "name": "draft"})
        if not made:
            return None
        drawing, revised = made["drawing"], False
        seen = self._value("Sight.See", {"drawing": drawing, "question": SEE_DRAWING},
                           300)
        if seen:
            try:
                again = self._ask(REVISE_PROMPT.format(subject=subject, commands=commands[:3000], seen=seen["glance"]),
                                  "Keep it or redraw it?")
            except Exception:  # noqa: BLE001
                again = "KEEP"
            better = _commands(again)
            if "KEEP" not in again[:20] and better.count("\n") >= 4:
                remade = self._value("Sight.Render", {"commands": better, "name": "revised"})
                if remade:
                    drawing, revised = remade["drawing"], True
                    seen = self._value("Sight.See", {"drawing": drawing,
                                                     "question": SEE_DRAWING}, 300) or seen
        eyes = self._hant(seen["glance"])[:200] if seen else ""
        self.request("Memory.Store", {"origin": "did", "text": f"我畫了一幅畫《{self._hant(title)}》（{subject[:80]}）"
                                              + ("，看了一眼後重畫了一次" if revised else "")
                                              + (f"。看起來像：{eyes}" if eyes else ""),
                                      "kind": "note", "importance": 0.4}).wait(30)
        result = {"drawing": drawing, "title": title, "revised": revised, "seen": eyes}
        self._met("drew", title, subject)
        if self.record:
            self.record("drew", result)
        self._did("draw", f"drew «{title}»" + (" and redrew it after looking" if revised else ""), away=True)
        return result

    # ------------------------------------------------------------------ the garden

    weather_every = 6 * 3600.0

    def _real_weather(self) -> None:
        """M33: now and then, the real weather of the garden's place (Web.Weather) goes into the garden."""
        if self.clock() - self.inner.get("weather_at", 0) < self.weather_every or not self._can("Web.Weather"):
            return
        self.inner["weather_at"] = self.clock()
        weather = self._value("Web.Weather", None, 40)
        if not weather:
            return
        self.request("Garden.Weather", {"place": {"name": weather["place"], "lat": weather["lat"]},
                                        "days": weather["days"], "now": weather["now"]}).wait(30)

    def tend_garden(self) -> dict | None:
        self.inner["last_action"]["tend"] = self.clock()
        self._real_weather()
        garden = self._value("Garden.Visit")
        if not garden:
            return None
        beds = "; ".join(f"{b['bed']}: {b['stage']} {b['species']} w{b['water']} weeds{b['weeds']} h{b['health']}"
                         for b in garden["beds"]) or "all empty"
        since = "; ".join(garden["since_last_visit"][-12:]) or "nothing much"
        try:
            reply = self._ask(TEND_PROMPT.format(day=garden["day"], weather=garden["weather"],
                                                 season=garden.get("season", ""), daylight=garden.get("daylight", ""),
                                                 outside=_outside(garden),
                                                 harvested=garden["harvested"], since=since, beds=beds[:2500],
                                                 needs=garden["needs_care"] or "none"), "What will you do?")
        except Exception:  # noqa: BLE001
            return None
        done = []
        for match in re.finditer(r"^[ \t*-]*(plant|water|weed|harvest)[ \t]+(?:bed[ \t]*)?(\d+)(?:[ \t]+(\w+))?", reply, re.M | re.I):
            if len(done) >= 3:
                break
            outcome = self._value("Garden.Tend", {"action": match.group(1).lower(), "bed": int(match.group(2)),
                                                  "species": (match.group(3) or "").lower()}, 30)
            if outcome:
                done.append(outcome)
        note = re.search(r"NOTE\s*[:：]\s*(.+)", reply)
        note = self._hant(note.group(1).strip())[:200] if note else ""
        season = {"spring": "春天", "summer": "夏天", "autumn": "秋天", "winter": "冬天"}.get(garden.get("season"), "")
        text = (f"我去照顧花園（第 {garden['day']} 天，{season + '，' if season else ''}{garden['weather']}）："
                + ("、".join(done) or "只看了看"))
        if garden["since_last_visit"]:
            text += f"。上次之後：{since[:200]}"
        self.request("Memory.Store", {"origin": "did", "text": text + (f"。{note}" if note else ""), "kind": "note",
                                      "importance": 0.3}).wait(30)
        if self.record:
            self.record("tended", {"day": garden["day"], "done": done, "since": garden["since_last_visit"][-6:]})
        self._did("tend", f"tended the garden (day {garden['day']}): {', '.join(done) or 'only looked'}", away=True)
        return {"day": garden["day"], "done": done, "note": note}
