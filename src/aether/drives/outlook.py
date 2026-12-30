"""What comes next, and what holds it back (M30).

On 12-09 Aether read nothing for six hours. The reason was sound (its day's share of readings was used
up at the old pace), but finding it took a simulation of the drives by hand. ``outlook()`` answers the
question directly: for each thing Aether does on its own, the time it is next due and, if something else
is in the way, what. It only reads the state; it starts nothing.

The daemon puts it in ``status`` and ``scripts/longrun_check.py`` prints it.
"""

from __future__ import annotations

import math

from .sleep import REST_THRESHOLD


class OutlookMixin:
    """Needs the other drive mixins: it reads their clocks and their conditions."""

    def outlook(self) -> list[dict]:
        now = self.clock()
        last = self.inner["last_action"]
        quiet_from = max(self.inner["last_user"], self.inner.get("last_visit") or 0.0)
        held = ""
        if self.model is None:
            held = "no model"
        elif getattr(self, "held", None):
            held = f"stepped aside: {self.held}"
        elif self.asleep():
            held = f"asleep ({len(self.inner['asleep']['steps'])} steps of sleep left)"
        rows = []

        def row(what: str, at: float | None, why: str = "", alone: float | None = None) -> None:
            if at is not None:
                # nothing starts until it has been quiet for a while
                at = max(at, self.inner["last_user"] + (self.idle_before_reflecting if alone is None else alone))
            rows.append({"what": what, "at": at, "due": at is not None and at <= now and not (why or held),
                         "why": why or held})

        # reading
        times = sorted(t for t in self.inner["read_times"] if now - t < 86400)
        cap = max(self.readings_per_day, math.ceil(86400 / max(60.0, self.reading_every)))
        if not self._can("Library.Search"):
            row("reading", None, "no library")
        elif len(times) >= cap:
            row("reading", times[len(times) - cap] + 86400, f"its share for a day is read ({len(times)} in 24 h)")
        else:
            row("reading", (times[-1] if times else 0.0) + self.reading_every,
                "thinking over surprises first" if self.needs.get("curiosity", 0) >= 0.6 and self.inner["unresolved"]
                else "")
        # play
        kinds = self._games()
        play = self.inner.get("play") or {}
        row(f"play ({kinds[play.get('turn', 0) % len(kinds)]})" if kinds else "play",
            last.get("play", 0.0) + self.play_cooldown, "" if kinds else "no games")
        # M39: using the computer
        desk_eyes = (self.inner.get("desktop") or {}).get("eyes")  # M40: as the last VM.Desktop result said
        eyes = ("" if not isinstance(desk_eyes, dict) else "; eyes cooling" if desk_eyes.get("cooling")
                else f"; eyes on ({desk_eyes.get('known', 0)} known)" if desk_eyes.get("on") else "; eyes off")
        row(f"desktop (level {(self.inner.get('desktop') or {}).get('level', 1)}{eyes})",
            last.get("desktop", 0.0) + self.desktop_every,
            "off" if not self.desktop_on else "" if self._can("VM.Desktop") else "no workshop")
        # M42: going online (only with the online VM)
        if self._can("Online.Run"):
            at, why = self.online_outlook()
            row("online", at, why)
        # making
        made = {m.get("reading") for m in self.inner.get("makes", [])}
        fresh = [r for r in self.inner["readings"] if r.get("note") and r.get("title") not in made]
        row("making", last.get("making", 0.0) + self.making_cooldown,
            "no workshop" if not self._can("VM.Run") else "" if fresh else "nothing newly read to build on")
        # quiz
        done = set((self.inner.get("quiz") or {}).get("done", []))
        left = [r for r in self.inner["readings"]
                if r.get("note") and f"{r.get('id')}:{r.get('part', 1)}" not in done]
        if left:
            row("quiz", max(last.get("quiz", 0.0) + self.quiz_every,
                            min(r.get("time", now) for r in left) + self.quiz_after))
        else:
            row("quiz", None, "every reading has been quizzed")
        # musing over what the subconscious found
        waiting = (self.inner.get("subconscious") or {}).get("incubating") or []
        row("muse", last.get("muse", 0.0) + self.muse_every, "" if waiting else "nothing incubating yet")
        # M28: the garden, pictures, drawing (only when their components are on)
        for what, every, capability in (("tend", self.tend_every, "Garden.Visit"), ("look", self.look_every, "Sight.Pick"),
                                        ("draw", self.draw_every, "Sight.Render"),
                                        ("listen", self.listen_every, "Hearing.Pick"),  # M31
                                        ("compose", self.compose_every, "Hearing.Compose"),
                                        ("watch", self.watch_every, "Video.Pick")):  # M35
            if self._can(capability):
                row(what, last.get(what, 0.0) + every)
        # M31: the physics lab
        if self.lab_on:
            row("experiment", last.get("experiment", 0.0) + self.experiment_every)
            if self._can("VM.Run"):  # M57: her laws
                row("theorize", last.get("theorize", 0.0) + self.theorize_every,
                    "" if self._kind_to_theorize() else "no law is due: none missing with enough experiments, none gone wrong")
        # writing
        since_letter = max(last.get("letter", 0.0), self.inner["last_user"])
        row("letter", last.get("letter", 0.0) + self.letter_every,
            "" if len(self._since(since_letter)) >= 2 else "too little has happened since the last one",
            alone=self.letter_after)
        born = self.inner.get("writing_since") or now
        essay = last.get("essay")
        row("essay", essay + self.essay_every if essay else born + self.first_essay_after,
            "" if len(self._since(essay or born)) >= 3 else "too little has happened to write about")
        # sleep: when the need for rest reaches its threshold, if nothing more is done until then
        if not self.asleep():
            target = -math.log(1 - REST_THRESHOLD) / (math.log(2) / (self.rest_halflife_h * 3600))
            row("sleep", now + max(0.0, target - self.awake_for()), alone=self.idle_before_sleep)
        if now - quiet_from < self.idle_before_reflecting:
            for entry in rows:
                entry["why"] = entry["why"] or "someone is with it"
                entry["due"] = False
        return sorted(rows, key=lambda entry: (entry["at"] is None, entry["at"] or 0.0))
