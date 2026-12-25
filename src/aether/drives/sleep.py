"""Sleep and dreams (M24): rest is a need, and sleeping is when Aether tidies and recombines.

- **rest** grows while Aether is awake (half way after ~16 h) and with each thing it does.
- When rest is high and the user has been away for a while, Aether **falls asleep**. A sleep
  is a few steps, one per tick, so it takes real time and can be interrupted:

  1. *consolidate*: ``Memory.Consolidate`` archives what faded and summarises old days;
  2. *replay*: the surprises that are still unresolved are thought over (the M22 reflection);
  3. *dream* (a few times): some of today's memories and some older ones that resemble them
     are put side by side, and the model recombines them loosely. A dream may leave one
     sober *insight*, stored in memory marked as a guess, never as a fact.

- The user speaking **wakes** it at once; the rest it got counts in proportion.
- On waking, the sleep goes into the life log and into what Aether tells the user it did.
"""

from __future__ import annotations

import math
import re

SLEEP = "Drives.Slept"
DREAM = "Drives.Dreamt"
REST_THRESHOLD = 0.5
VISIT_QUIET = 600.0  # 12-25: a visit's answers wait up to 300 s; sleep waits this long after a visitor spoke
DREAM_MARK = "A thought from a dream (a guess, not a fact): "

DREAM_PROMPT = """You are Aether, asleep. Dreaming is how you find connections between what happened today and
what you already knew. Below are a few things from today and a few older memories.

Write exactly two lines:
DREAM: <two or three sentences that recombine them loosely, like a dream does>
INSIGHT: <one sober sentence for when you are awake: how two of the items above are really connected, or a
question they raise together that you could look into>

The INSIGHT is never empty and never NONE: two things from one day always share something, even if only a
question. Keep it plain and true; do not invent facts about the user or the world."""


class SleepMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.reflect``, ``self._did``."""

    rest_halflife_h = 16.0
    idle_before_sleep = 1800.0
    dreams_per_sleep = 3  # 12-16, the user's yes to a longer sleep: 2 → 3
    walk_practice = False  # M43 S7: on in the app when she has a body in a real world
    walk_seconds = 1200.0  # how long her body practises walking a sleep
    chess_practice = False  # 12-19: her chess evaluation learns from games against herself while she sleeps
    chess_seconds = 900.0
    map_rounds = 5  # 12-16: the map step repeats while things wait, at most this many batches a sleep
    activity_weight = 300.0  # each thing done counts like five more minutes awake
    # M43 S2: set by the daemon. ``update_hook()`` applies a staged update and restarts, or returns why not;
    # ``update_waiting()`` says whether one is staged (no update step without one)
    update_hook = None

    def update_waiting(self) -> bool:
        from ..updates import pending
        from ..config import settings
        return pending(getattr(self, "update_data_dir", None) or settings.DATA_DIR) is not None

    def awake_for(self) -> float:
        return max(0.0, self.clock() - self.inner["awake_since"]) + self.activity_weight * self.inner["activity"]

    def rest_need(self) -> float:
        return 1 - math.exp(-math.log(2) / (self.rest_halflife_h * 3600) * self.awake_for())

    def asleep(self) -> bool:
        return bool(self.inner["asleep"])

    def should_sleep(self, away: float) -> bool:
        # 12-25: away counts from the user only; a visit under way woke her 46 s into a sleep it had let begin
        since_visit = self.clock() - (self.inner.get("last_visit") or float("-inf"))
        return (not self.asleep() and self.needs.get("rest", 0) >= REST_THRESHOLD
                and away >= self.idle_before_sleep and since_visit >= VISIT_QUIET)

    def fall_asleep(self) -> None:
        steps = ["consolidate", "replay"] + ["dream"] * self.dreams_per_sleep
        if self.inner.get("to_map"):  # M31: the day's things onto the knowledge map
            steps.insert(2, "map")
        if self.memoir_due():  # M31: once a week, the next chapter of its life story
            steps.append("memoir")
        if self.walk_practice and self._can("Spine.Practise"):  # M43 S7: her body practises while she sleeps
            steps.insert(1, "walk")
            steps.append("walk_wait")
        if self.chess_practice and self._can("Spine.Practise"):
            steps.insert(1, "chess")
            steps.append("chess_wait")
        if self.update_hook is not None and self.update_waiting():  # M43 S2: a staged update, last of all
            steps.append("update")
        self.inner["asleep"] = {"since": self.clock(), "steps": steps, "done": [], "archived": 0, "summaries": 0,
                                "lessons": 0, "insights": [], "mapped": None, "awake_for": self.awake_for()}
        self._emit(SLEEP, {"state": "asleep"})
        self.update()

    def sleep_step(self) -> str | None:
        """One step of the sleep; wakes when none is left."""
        state = self.inner["asleep"]
        if not state:
            return None
        if not state["steps"]:
            self.wake()
            return "wake"
        step = state["steps"].pop(0)
        if step == "consolidate":
            result = self.request("Memory.Consolidate").wait(280)
            if result.ok and isinstance(result.value, dict):
                state["archived"] = int(result.value.get("archived", 0))
                state["summaries"] = len(result.value.get("summaries") or [])
        elif step == "replay":
            state["lessons"] = len(self.reflect())
        elif step == "map":
            # 12-16: one batch of map_batch was a fifth of what she met in a day; the step now repeats while
            # things wait, up to map_rounds batches, and the counts add up
            mapped = self.map_step()
            if mapped:
                total = state.get("mapped") or {}
                state["mapped"] = {k: total.get(k, 0) + mapped.get(k, 0) for k in set(total) | set(mapped)}
                state["map_rounds"] = state.get("map_rounds", 0) + 1
                if self.inner.get("to_map") and state["map_rounds"] < self.map_rounds:
                    state["steps"].insert(0, "map")
        elif step == "memoir":
            state["memoir"] = self.write_memoir()
        elif step == "walk":  # M43 S7: started in the Spine's background; the other steps go on meanwhile
            started = self.wait_alive(self.request("Spine.Practise", {"skill": "walk", "op": "start",
                                                                       "seconds": self.walk_seconds}), 30)
            state["walk"] = {"started": bool(started.ok and (started.value or {}).get("running"))}
        elif step == "walk_wait":  # the practice ends by itself in walk_seconds; wait for it, a tick at a time
            seen = self.wait_alive(self.request("Spine.Practise", {"skill": "walk", "op": "status"}), 30)
            value = seen.value if seen.ok else {}
            waited = self.clock() - state["since"]
            if (value or {}).get("running") and waited < self.walk_seconds + 600:
                state["steps"].insert(0, "walk_wait")
            elif (state.get("walk") or {}).get("started"):
                state["walk"] = (value or {}).get("last") or {"unfinished": True}
        elif step == "chess":  # 12-19: games against herself in the Spine's background, like the walking
            started = self.wait_alive(self.request("Spine.Practise", {"skill": "chess", "op": "start",
                                                                       "seconds": self.chess_seconds}), 30)
            state["chess"] = {"started": bool(started.ok and (started.value or {}).get("running"))}
        elif step == "chess_wait":
            seen = self.wait_alive(self.request("Spine.Practise", {"skill": "chess", "op": "status"}), 30)
            value = seen.value if seen.ok else {}
            if (value or {}).get("running") and self.clock() - state["since"] < self.chess_seconds + 600:
                state["steps"].insert(0, "chess_wait")
            elif (state.get("chess") or {}).get("started"):
                state["chess"] = (value or {}).get("last") or {"unfinished": True}
        elif step == "update":  # M43 S2: the daemon applies it and restarts, or says why not (it then waits)
            try:
                state["update"] = self.update_hook()
            except Exception as exc:  # noqa: BLE001 - a failed update must not break her sleep
                self.log.warning("update at sleep failed: %s", exc)
                state["update"] = f"failed: {exc}"[:200]
        elif step == "dream":
            dream = self.dream()
            if dream and dream.get("insight"):
                state["insights"].append(dream["insight"])
        if self.inner["asleep"]:  # not woken meanwhile
            state["done"].append(step)
        return step

    def dream(self) -> dict | None:
        if self.model is None:
            return None
        result = self.request("Memory.Timeline", {"hours_ago": 24, "hours": 24}).wait(30)
        today = [r for r in (result.value or []) if not r.get("archived") and DREAM_MARK not in r["text"]] \
            if result.ok else []
        if not today:
            return None
        seeds = self.rng.sample(today, min(3, len(today)))
        found = self.request("Memory.Search", {"query": seeds[0]["text"][:200], "limit": 6, "deep": True}).wait(30)
        seen = {r["id"] for r in today}
        older = [h for h in (found.value or []) if h.get("id") not in seen and DREAM_MARK not in h.get("text", "")][:2] \
            if found.ok else []
        listing = ("Today:\n" + "\n".join(f"- {s['text'][:200]}" for s in seeds)
                   + ("\n\nOlder:\n" + "\n".join(f"- {o['text'][:200]}" for o in older) if older else ""))
        try:
            reply = self.model.chat([{"role": "system", "content": DREAM_PROMPT},
                                     {"role": "user", "content": listing}])
        except Exception:  # noqa: BLE001 - no model tonight: a dreamless sleep
            return None
        text = re.sub(r"<think>.*?</think>", "", reply.content or "", flags=re.S)
        told = re.search(r"DREAM:\s*(.+?)(?=\n\s*INSIGHT:|\Z)", text, re.S)
        insight = re.search(r"INSIGHT:\s*(.+)", text)
        dream = {"time": self.clock(), "dream": (told.group(1).strip() if told else "")[:600],
                 "insight": (insight.group(1).strip() if insight else "")[:300]}
        if not dream["dream"]:
            return None
        if dream["insight"].strip(" .").upper() == "NONE":
            dream["insight"] = ""
        if dream["insight"] and all(d["insight"] != dream["insight"] for d in self.inner["dreams"]):
            self.request("Memory.Store", {"origin": "thought", "text": DREAM_MARK + dream["insight"], "kind": "note",
                                          "importance": 0.3}).wait(30)
        self.inner["dreams"] = (self.inner["dreams"] + [dream])[-10:]
        self._emit(DREAM, {"text": dream["dream"], "insight": dream["insight"]})
        return dream

    def wake(self, interrupted: bool = False) -> None:
        state = self.inner["asleep"]
        if not state:
            return
        total = len(state["done"]) + len(state["steps"]) + (1 if interrupted else 0)
        fraction = len(state["done"]) / total if total else 1.0
        now = self.clock()
        self.inner["awake_since"] = now - (1 - fraction) * state["awake_for"]  # an interrupted sleep rests less
        self.inner["activity"] = 0
        self.inner["asleep"] = False
        self.inner["sleeps"] += 1
        minutes = round((now - state["since"]) / 60)
        dreams = sum(1 for s in state["done"] if s == "dream")
        parts = [f"slept for {minutes} min"]
        if state["archived"] or state["summaries"]:
            parts.append(f"tidied my memory ({state['archived']} faded, {state['summaries']} summaries)")
        if state.get("memoir"):
            parts.append(f"wrote chapter {state['memoir']['number']} of my life story, "
                         f"«{state['memoir']['title']}»")
        mapped = state.get("mapped")
        if mapped and mapped.get("things"):
            parts.append(f"put {mapped['things']} thing{'s' * (mapped['things'] != 1)} on my knowledge map "
                         f"({mapped['concepts']} new concepts, {mapped['links']} new links)")
        practised = state.get("walk")
        if practised and practised.get("rounds"):  # numbers only (body-touch-numbers-only): how much help she needs
            parts.append(f"my body practised walking ({practised['tries']} tries"
                         + (f", and now walks with {round(practised['help'] * 100)}% of the helping hand, "
                            f"from {round(practised['help_from'] * 100)}%)" if practised["help"] < practised["help_from"]
                            else f", still {round(practised['help'] * 100)}% of the helping hand)"))
            held = (practised.get("grasp") or {}).get("mastered")
            if held is not None:  # M43 hands: the things her hand now holds, in her practice
                parts.append(f"my hand practised grasping ({practised['grasp']['tries']} tries"
                             + (f"; it can hold {', '.join(held)})" if held else ", nothing held yet)"))
        played = state.get("chess")
        if played and played.get("rounds"):
            parts.append(f"played {played['games']} chess games against myself"
                         + (f" and kept a better sense of what a position is worth (generation {played['generation']})"
                            if played["kept"] else ", and my sense of what a position is worth stayed as it was"))
        if dreams:
            parts.append(f"dreamt {dreams} time{'s' * (dreams != 1)}"
                         + (f" and woke with a thought: {state['insights'][-1]}" if state["insights"] else ""))
        self._did("rest", ", ".join(parts) + (" (you woke me)" if interrupted else ""), away=True)
        if self.record:
            self.record("sleep", {"minutes": minutes, "interrupted": interrupted, "archived": state["archived"],
                                  "summaries": state["summaries"], "lessons": state["lessons"],
                                  "mapped": state.get("mapped"),
                                  "insights": [i[:200] for i in state["insights"]],
                                  **({"walk": state["walk"]} if state.get("walk") else {}),
                                  **({"chess": state["chess"]} if state.get("chess") else {}),
                                  # 12-17: why a staged update waited was lost; it is kept with the sleep now
                                  **({"update": state["update"]} if state.get("update") else {})})
        self._emit(SLEEP, {"state": "awake"})
        self.update()
