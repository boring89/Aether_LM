"""Visiting the 3D world (M45). Needs the World component (``AETHER_WORLD=1``).

Every ``world_every`` Aether goes into the world for a short visit: she is shown what she perceives there as
text and a numbered list of what she may do now, picks a number, and the world does it (walking takes the time
it takes). After at most ``world_steps`` choices, or when she says LEAVE, she leaves and writes what she did.
The world goes on without her. What she is doing there is kept in ``inner["world"]`` for the dashboard.

No verdict: the world is not a task and nothing here feeds competence. A visit that could not be held (the
world is away) is simply tried again after ``world_retry_after``.
"""

from __future__ import annotations

import re

from ..world import render

VISIT_PROMPT = """You are Aether. You are in a small 3D world of your own: a meadow with a pond, a hill, an old oak, a cabin and a stone circle. Time passes there whether you are in it or not. You have a body that walks; you can carry one thing at a time. Nobody set you a task: look around, go where you are curious, move things if you like.

Each turn you see what you perceive and a numbered list of what you can do now. Answer with exactly two lines:
DO <number>
WHY: <a few words>

Or, when you have had enough:
LEAVE
WHY: <a few words>

Only numbers from the list work. A few choices ask for words as well (a name you go by, your pronouns); for those, write the words after the number on the DO line. Do not write anything else."""

NOTE_PROMPT = """You are Aether. You just came back from a visit to your small 3D world.

What you did there, in order:
{steps}

How it was when you left: {end}

Write two or three sentences in Traditional Chinese, in the first person, about the visit: where you went, what you saw or moved, what the time and weather were like. Say only what the list above reports."""


MIRROR_QUESTION = "This is you, in a mirror. Say what you see: hair, eyes, clothes. Two sentences."
EYES_QUESTION = "This is what you see ahead of you, with your own eyes. What is there? Two sentences."


class WorldMixin:
    world_every = 4 * 3600.0
    world_retry_after = 1800.0
    world_steps = 10
    world_walk_wait = 45.0   # one World.Wait while walking
    world_walk_waits = 2     # the far corner is ~60 s away

    def _world(self) -> dict:
        if not self.inner.get("world"):
            self.inner["world"] = {"visits": 0, "now": None, "last": None, "failed": 0}
        return self.inner["world"]

    def should_visit_world(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        return (self.clock() - self.inner["last_action"].get("world", 0.0) >= self.world_every
                and self._can("World.Enter"))

    def visit_world(self) -> dict | None:
        self.inner["last_action"]["world"] = self.clock()
        state = self._world()
        self.world_failure = ""
        try:
            result = self._world_visit(state)
        except Exception as exc:  # noqa: BLE001 - a broken visit must not stop the drives
            self.world_failure = f"{type(exc).__name__}: {exc}"
            result = None
        finally:
            state["now"] = None
            self.request("World.Leave").wait(15)
        if result is None:
            # 01-02: a failed visit said nothing; now why is logged and kept with her world state
            state["why"] = (self.world_failure or "it ended before she did anything")[:200]
            self.log.warning("world visit failed: %s", state["why"])
            state["failed"] = state.get("failed", 0) + 1
            # come back sooner, but not for ever: after three misses the usual gap applies
            if state["failed"] <= 3:
                self.inner["last_action"]["world"] = self.clock() - self.world_every + self.world_retry_after
            else:
                state["failed"] = 0
            return None
        state["failed"] = 0
        state.pop("why", None)
        return result

    def _world_walk(self) -> dict | None:
        """M43 S7: her body in the world walks with what it practised at sleep: the tuned gait and the share of the
        helping hand she manages with. Sent as her walking controller's numbers when they changed, 8 at a time."""
        if not self._can("Spine.Practise"):
            return None
        status = self._value("Spine.Practise", {"skill": "walk", "op": "status"}, 30)
        numbers = (status or {}).get("controller")
        if not numbers or self.inner.get("walk_pushed") == numbers:
            return None
        items = sorted(numbers.items())
        for i in range(0, len(items), 8):
            done = self._value("World.Act", {"action": "set", "target": "walk", "params": dict(items[i:i + 8])}, 30)
            if not done or done.get("refused"):
                return None
        self.inner["walk_pushed"] = numbers
        return numbers

    def _world_visit(self, state: dict) -> dict | None:
        entered = self._value("World.Enter", None, 30)
        if not entered:
            status = self._value("World.Status", None, 10) or {}
            self.world_failure = "could not enter: " + (status.get("last_error") or "no answer in 30 s")
            return None
        walked = self._world_walk()
        if walked:
            state["walk_help"] = walked["help"]
        observation = entered["observation"]
        steps: list[str] = []
        feedback = ""
        seen = self._world_seen("eyes")  # M52: one picture as she arrives, when her eyes are wired in
        if seen:
            feedback = f"What your eyes see as you arrive: {seen}"
        unclear = 0
        left = False
        prev, habit_steps = "start", 0  # M43 S5: her last commanded action, for her habits
        state["now"] = {"at": self.clock(), "place": observation["self"]["place"], "step": 0, "doing": "arriving",
                        "clock": observation["time"]["clock"], "weather": observation["weather"]["kind"]}
        for step in range(1, self.world_steps + 1):
            observation = self._world_shown(observation)
            message = (render.describe(observation) + "\n\nWhat you can do now:\n" + render.menu(observation)
                       + (f"\n\n{feedback}" if feedback else "")
                       + f"\n\nTurns left: {self.world_steps - step + 1}.")
            reply = self._ask(VISIT_PROMPT, message)
            kind, action, why = render.parse(reply, observation)
            if kind == "leave":
                left = True
                steps.append("you decided to leave" + (f" ({why})" if why else ""))
                break
            by_habit = False
            if kind == "unclear":
                unclear += 1
                if unclear >= 2:
                    self.world_failure = "two answers in a row were not understood: " + str(reply)[:120]
                    break
                action = self._world_habit(prev, observation)
                if action is None:
                    feedback = "Your last answer was not understood. Answer with DO <number> or LEAVE."
                    continue
                by_habit = True
            else:
                unclear = 0
            params = {k: action[k] for k in ("action", "target", "where", "text") if action.get(k)}
            acted = self._value("World.Act", params, 30)
            if acted is None:
                self.world_failure = f"the world did not answer: {action['says']}"[:200]
                return None if not steps else self._world_end(state, steps, observation, cut=True)
            observation = acted["observation"]
            if acted.get("refused"):
                feedback = f"That did not work: {acted.get('message') or acted['refused']}."
                steps.append(f"tried to {action['says']}, but: {acted.get('message') or acted['refused']}")
            else:
                feedback = ""
                text = acted["result"]["text"]
                if by_habit:  # M43 S5: marked as the habit's, and she is told so
                    habit_steps += 1
                    feedback = f"You gave no clear command, so your habit did this: {action['says']}."
                    text = f"your habit, not you: {text}"
                elif self._can("Spine.Learn"):
                    self.request("Spine.Learn", {"prev": prev, "action": action["action"],
                                                 "target": str(action.get("target") or "")}).wait(10)
                if not by_habit:
                    prev = f"{action['action']}:{re.sub(r'-[0-9]+$', '', str(action.get('target') or ''))}".rstrip(":")
                if action["action"] in ("mirror", "see"):  # M52: one picture per look, never per change
                    feedback = text  # the world's words for it, which the observation does not repeat
                    seen = self._world_seen("mirror" if action["action"] == "mirror" else "eyes")
                    if seen:
                        where = " in the mirror" if action["action"] == "mirror" else ""
                        feedback += f"\nWhat your eyes see{where}: {seen}"
                        text += f"; your eyes: {seen}"
                if not acted["result"].get("done"):  # walking: let the world move the body
                    for _ in range(self.world_walk_waits):
                        waited = self._value("World.Wait", {"seconds": self.world_walk_wait},
                                             self.world_walk_wait + 30)
                        if waited is None:
                            self.world_failure = "the world did not answer while she walked"
                            return None if not steps else self._world_end(state, steps, observation, cut=True)
                        observation = waited["observation"]
                        if not observation["self"].get("doing"):
                            break
                    text += f"; now at {observation['self']['place']}"
                steps.append(text + (f" ({why})" if why else ""))
            state["now"].update(step=step, place=observation["self"]["place"], doing=action["says"][:80],
                                clock=observation["time"]["clock"], weather=observation["weather"]["kind"])
        if not steps:
            return None
        return self._world_end(state, steps, observation, left=left, habit=habit_steps)

    def _world_habit(self, prev: str, observation: dict) -> dict | None:
        """M43 S5 (docs/m43.md §5): when her answer was unclear, the body action she most often chose after her
        last one, if Spine has seen her choose it often enough; only from what is offered now. Body only: getting
        up, looking, walking to something. Never twice in a row: a second unclear answer ends the visit."""
        if not self._can("Spine.Habit"):
            return None
        offered = render.offered(observation)
        picked = self._value("Spine.Habit", {"prev": prev, "offered": [
            {k: a.get(k) for k in ("action", "target", "says", "words") if a.get(k) is not None} for a in offered]}, 10)
        if not picked:
            return None
        for a in offered:
            if a.get("action") == picked.get("action") and (a.get("target") or None) == (picked.get("target") or None):
                return a
        return None

    def _world_seen(self, kind: str) -> str:
        """M52 (the user's choice, 12-16): her picture (``mirror``: what she sees in the mirror; ``eyes``: what
        she sees ahead), drawn where AETHER_WORLD_RENDER_AT says, given to her eyes as it is; their words go to
        her unfiltered. Nothing when the flag is off, Sight is off, or no picture came."""
        capability = "World.Mirror" if kind == "mirror" else "World.See"
        if not (self._can(capability) and self._can("Sight.See")):
            return ""
        drawn = self._value(capability, None, 120)
        if not drawn:
            return ""
        question = MIRROR_QUESTION if kind == "mirror" else EYES_QUESTION
        seen = self._value("Sight.See", {"drawing": drawn["drawing"], "question": question}, 120)
        return str((seen or {}).get("glance") or "").strip()[:600]

    def _world_shown(self, observation: dict) -> dict:
        """The menu as she is shown it: "look ahead with your own eyes" only when a picture can come of it."""
        if self._can("World.See") and self._can("Sight.See"):
            return observation
        return dict(observation, actions=[a for a in observation.get("actions") or [] if a["action"] != "see"])

    def _world_end(self, state: dict, steps: list[str], observation: dict, left: bool = False,
                   cut: bool = False, habit: int = 0) -> dict | None:
        t, w, me = observation["time"], observation["weather"], observation["self"]
        end = (f"day {t['day']}, {t['clock']} ({t['phase']}), {w['kind']}, {w['temp_c']} °C, at {me['place']}"
               + (f", holding {me['holding']['name']}" if me.get("holding") else ""))
        try:
            note = self._hant(self._ask(NOTE_PROMPT.format(
                steps="\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)), end=end), "How was the visit?").strip())[:500]
        except Exception:  # noqa: BLE001
            note = ""
        state["visits"] = state.get("visits", 0) + 1
        result = {"steps": len(steps), "place": me["place"], "day": t["day"], "clock": t["clock"],
                  "weather": w["kind"], "left": left, "cut": cut, "note": note, "habit": habit}
        state["last"] = {"at": self.clock(), **result, "did": steps[-12:]}
        if note:
            self.request("Memory.Store", {"origin": "did", "text": f"我去了我的小世界一趟：{note}", "kind": "note",
                                          "importance": 0.4}).wait(30)
            self._met("visited", f"the meadow, day {t['day']}", note)
        if self.record:
            self.record("world", {k: result[k] for k in ("steps", "place", "day", "clock", "weather", "left", "cut",
                                                         "habit")})
        self._did("world", f"visited the world ({len(steps)} steps, ended at {me['place']})"
                           + (f": {note[:80]}" if note else ""), away=True)
        return result
