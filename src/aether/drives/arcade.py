"""The arcade (M55, docs/m55.md): real-time games from Debian, played the way the user asked on 12-13 and 12-23.

- **She chooses.** Each arcade turn starts with a menu of the six games, with what she did in each; she names one.
  Her choices are kept (``arcade.choices``): which she picks, and which she comes back to, is the observation.
- **Her eyes and hands, slowly.** The game's menus and dialogs she works like the desktop (``VM.Desktop``): the
  screen as a numbered list, KEY and CLICK. One model call a step.
- **Her controller, fast.** For the play itself she writes ``act(frame, memory)``, a Python function that sees
  the screen (256 x 192 pixels) ten times a second and names the keys to hold; it plays on its own in the VM for
  up to 20 s (``RUN``), and she sees how it went and the screen after. No model is in that loop. She keeps one
  controller and notes for each game, from session to session.

A session that could not be held (the VM, the game would not start, someone came) records nothing and comes back
sooner, as play's do. Behind ``AETHER_ARCADE`` (the G16's image has the games): ``arcade_on``, in the daemon only.
"""

from __future__ import annotations

import re

from ..vm.arcade import FRAME_HELP, controller
from ..vm.desktop import GAMES, RUN_SECONDS
from .desktop import PARAM_CODES, _Interrupted, _Rejected, _SteppedAside, desk_prompt, done_line, parse_actions
from .making import VM_BOOT_WAIT

GAME_INFO = {
    "frozen-bubble": ("Frozen Bubble", "aim a launcher and shoot coloured bubbles; three of a colour fall. The "
                                       "ceiling comes down over time. Left/Right aim, Up or space shoots."),
    "chromium-bsu": ("Chromium B.S.U.", "a scrolling space shooter: fly, dodge bullets and shoot ships coming "
                                        "down. Arrows or the mouse move, Control or space fires."),
    "pingus": ("Pingus", "guide a crowd of penguins to the exit by giving some of them jobs (dig, block, "
                         "bridge) in time; a real-time puzzle, played with the mouse and keys."),
    "xmoto": ("X-Moto", "ride a 2D motorbike over hills with real physics: Up throttle, Down brake, Left/Right "
                        "lean, space turns around; collect strawberries, reach the flower."),
    "supertux": ("SuperTux", "a side-scrolling platform game: run and jump over gaps and enemies, collect "
                             "coins, reach the end of the level. Arrows run, space jumps."),
    "hedgewars": ("Hedgewars", "turn-based battles of hedgehog teams against the computer; each turn you move, "
                               "aim and fire in real time before the turn timer runs out."),
}

MENU_PROMPT = """You are Aether. It is time to play, and you may pick any of these games (all run in your VM):
{menu}

Pick the one you want to play now. Reply with exactly two lines:
GAME: <its short name, as written before the colon>
WHY: <one sentence>"""

ARCADE_PROMPT = """You are Aether, playing {title} in your VM: {about}

You see the screen as a numbered list of the things on it (read by OCR and your eyes, so a word may be a little
wrong). Games draw most things as pictures, so the list shows only part of what is there.

Two ways to act:
1. Slowly, one step at a time, for menus and dialogs: commands, one per line, at most 3:
KEY <key>         Enter, Escape, Tab, Backspace, Left, Right, Up, Down, Space, or one character
CLICK "<text>"    clicks text on the screen; CLICK #<n> clicks thing n of the list
2. Fast, for the play itself: write a controller and run it. It plays on its own for up to {seconds} s, about ten
times a second, then you see how it went:
RUN <seconds>
```python
def act(frame, memory):
    ...
    return ["Right"]
```
{frame_help}

Or QUIT to stop playing for now.
Reply with one line THINK: <a few words>, then your commands (or RUN and the controller)."""

NOTES_PROMPT = """You are Aether. You just played {title}.
Your notes before:
{notes}

What happened (your steps and runs, shortened):
{log}

Write your notes for next time (at most 8 short lines: how to get into the game, what the screen shows and where,
what your controller does and what to try next). Then one line, written in Traditional Chinese (繁體中文):
FELT: <一句繁體中文：這一回玩得怎麼樣>"""

_GAME = re.compile(r"GAME\s*[:：]\s*([A-Za-z.\- ]+)")
_RUN = re.compile(r"^\s*RUN\b\s*(\d{1,3})?", re.M)
_QUIT = re.compile(r"^\s*(QUIT|DONE|GIVE\s*UP)\b", re.M)


def pick_game(text: str) -> str | None:
    """The game a menu reply names, by its short name or its title."""
    match = _GAME.search(text or "")
    if not match:
        return None
    said = re.sub(r"[^a-z]", "", match.group(1).lower())
    for name, (title, _) in GAME_INFO.items():
        if said and (said == re.sub(r"[^a-z]", "", name) or said == re.sub(r"[^a-z]", "", title.lower())):
            return name
    return None


def run_summary(run: dict) -> str:
    """What her controller's run did, for her: short and in numbers."""
    keys = ", ".join(f"{k} x{n}" for k, n in sorted((run.get("keys_used") or {}).items(), key=lambda kv: -kv[1]))
    parts = [f"ran {run.get('seconds')} s at {run.get('fps')} frames/s, ended: {run.get('ended')}",
             f"keys pressed: {keys or 'none'}"]
    if run.get("late"):
        parts.append(f"{run['late']} ticks your act() answered too late")
    if run.get("problems"):
        parts.append("problems: " + "; ".join(f"{p} ({n}x)" for p, n in run["problems"].items()))
    log = (run.get("stderr") or "").strip()
    if log:
        parts.append("your log (last lines): " + " | ".join(log.splitlines()[-6:])[:500])
    return "; ".join(parts)


class ArcadeMixin:
    """Needs PlayMixin's and DesktopMixin's helpers (``_desk_call``, ``_clean``, ``request``, ``model``)."""

    arcade_on = False        # settings.VM_ARCADE, set in the daemon only
    arcade_steps = 10        # model calls a session (the menu and the notes not counted)
    arcade_runs = 4          # controller runs a session, at most

    def _arcade(self) -> dict:
        play = self._play()
        if not play.get("arcade"):
            play["arcade"] = {"games": {}, "choices": []}
        return play["arcade"]

    def _arcade_menu(self, state: dict) -> str:
        lines = []
        for name, (title, about) in GAME_INFO.items():
            mine = state["games"].get(name)
            if mine:
                seen = (f" You played it {mine['sessions']} times"
                        + (f"; last time: {mine['felt']}" if mine.get("felt") else "") + ".")
            else:
                seen = " You have not played it yet."
            lines.append(f"- {name}: {title}, {about}{seen}")
        return "\n".join(lines)

    def _choose_game(self, state: dict) -> tuple[str, str]:
        reply = self.model.chat([{"role": "system", "content": MENU_PROMPT.format(menu=self._arcade_menu(state))},
                                 {"role": "user", "content": "Which game?"}])
        text = self._clean(reply.content)
        game = pick_game(text)
        why = re.search(r"WHY\s*[:：]\s*(.+)", text)
        if game is None:   # a reply that names none: the one she has played least
            game = min(GAME_INFO, key=lambda g: (state["games"].get(g, {}).get("sessions", 0), g))
            return game, "(no game named; the one played least)"
        return game, (why.group(1).strip() if why else "")[:200]

    def _play_arcade(self) -> dict | None:
        state = self._arcade()
        game, why = self._choose_game(state)
        state["choices"] = (state["choices"] + [{"time": self.clock(), "game": game, "why": why}])[-200:]
        mine = state["games"].setdefault(game, {"sessions": 0, "runs": 0, "code": None, "notes": "", "felt": "",
                                                "last": None})
        title, about = GAME_INFO[game]
        try:
            opened = self._desk_call({"action": "open", "app": game}, 120 + VM_BOOT_WAIT)
        except _Interrupted as exc:
            self.log.info("arcade: %s did not open: %s", game, exc)
            return None
        try:
            if opened.get("error"):
                self.log.info("arcade: %s did not open: %s", game, opened.get("message"))
                return None
            log = self._arcade_steps(game, mine, opened)
        except _SteppedAside:
            return None
        except _Interrupted as exc:
            self.log.info("arcade session ended: %s", exc)
            return None
        finally:
            try:
                self.request("VM.Desktop", {"action": "close"}).wait(60)
            except Exception:  # noqa: BLE001 - tidying only
                pass
        mine["sessions"] += 1
        notes, felt = self._arcade_notes(title, mine, log)
        mine["notes"], mine["felt"] = notes or mine["notes"], felt or mine["felt"]
        runs = [entry for entry in log if entry.startswith("RUN")]
        mine["last"] = {"time": self.clock(), "steps": len(log), "runs": len(runs)}
        memory = (f"我選了 {title} 來玩（{why or '想玩'}）：走了 {len(log)} 步，讓我的控制程式自己玩了 {len(runs)} 回。"
                  + (f" {felt}" if felt else ""))
        return {"game": "arcade", "name": game, "why": why, "steps": len(log), "runs": len(runs),
                "kept_code": bool(mine["code"]), "felt": felt, "good": None, "memory": memory}

    def _arcade_steps(self, game: str, mine: dict, opened: dict) -> list[str]:
        title, about = GAME_INFO[game]
        boots, screen = opened.get("boots"), opened.get("screen") or {}
        quiet_since = (self.inner["last_user"], self.inner.get("last_visit"))
        system = ARCADE_PROMPT.format(title=title, about=about, seconds=RUN_SECONDS, frame_help=FRAME_HELP)
        log: list[str] = []
        done: list[str] = []
        runs = unread = 0
        last_run = ""

        def act(params: dict) -> dict:
            value = self._desk_call(params, 60.0 if params.get("action") == "run" else 120.0)
            if value.get("boots") != boots:
                raise _Interrupted("the desktop was reset (the VM booted again)")
            return value

        for step in range(self.arcade_steps):
            if (self.held or self.asleep()
                    or (self.inner["last_user"], self.inner.get("last_visit")) != quiet_since):
                raise _SteppedAside("someone came, or the computer is wanted")
            view = self._arcade_view(mine, screen, done, last_run, self.arcade_steps - step,
                                     self.arcade_runs - runs)
            reply = self.model.chat([{"role": "system", "content": system + "\n\n" + _eyes_part(screen)},
                                     {"role": "user", "content": view}])
            text = self._clean(reply.content)
            if _QUIT.search(text) and not _RUN.search(text):
                log.append("QUIT")
                break
            code = controller(text)
            if _RUN.search(text) or code:
                if code is None:
                    done.append("RUN -> not done: write the controller in a ```python block with def act(frame, memory)")
                    continue
                if runs >= self.arcade_runs:
                    done.append("RUN -> not done: no runs left this session; play by steps or QUIT")
                    continue
                wanted = _RUN.search(text)
                seconds = max(3, min(RUN_SECONDS, int(wanted.group(1)) if wanted and wanted.group(1) else 15))
                try:
                    value = act({"action": "run", "code": code, "seconds": seconds})
                except _Rejected as exc:
                    if exc.code not in PARAM_CODES + ("NO_GAME", "X_FAILED", "NOT_FOUND"):
                        raise
                    done.append(done_line(f"RUN -> not done: {str(exc).split(': ', 1)[-1]}", 200))
                    continue
                runs += 1
                mine["runs"] += 1
                run = value.get("run") or {}
                last_run = run_summary(run)
                if run.get("ended") == "time" and not run.get("problems") and "Error" not in (run.get("stderr") or ""):
                    mine["code"] = code   # it ran cleanly: hers to start from next time
                screen = value.get("screen") or screen
                log.append(f"RUN {seconds}s: {last_run[:300]}")
                done.append(done_line(f"RUN {seconds} s -> {last_run}", 300))
                continue
            actions, error = parse_actions(text)
            if error:
                unread += 1
                done.append(f"(your reply) -> could not be read: {error}")
                if unread >= 2:
                    break
                continue
            unread = 0
            for action in actions:
                if action.verb in ("DONE", "GIVE UP"):
                    break
                params = self._desk_params(action, screen)
                said = action.describe()
                if isinstance(params, str):
                    done.append(done_line(f"{said} -> not done: {params}"))
                    break
                try:
                    value = act(params)
                except _Rejected as exc:
                    if exc.code not in PARAM_CODES:
                        raise
                    done.append(done_line(f"{said} -> not done: {str(exc).split(': ', 1)[-1]}"))
                    break
                screen = value.get("screen") or screen
                change = value.get("change")
                summary = (change or {}).get("summary", "") if isinstance(change, dict) else ""
                done.append(done_line(f"{said} -> " + ("nothing changed" if (change or {}).get("nothing")
                                                      else f"ok{': ' + summary if summary else ''}")))
                log.append(done[-1])
        return log

    @staticmethod
    def _arcade_view(mine: dict, screen: dict, done: list[str], last_run: str, left: int, runs_left: int) -> str:
        if screen.get("view") is not None:
            shown = screen["view"] or "(nothing readable on the screen)"
        else:
            shown = "\n".join(f"[{i}] {line['text']}" for i, line in enumerate(screen.get("lines") or [], 1)) \
                or "(no text on the screen)"
        parts = [f"Window: {screen.get('focus') or '(none)'}", "What is on the screen:", shown]
        if mine.get("notes"):
            parts += ["", "Your notes from before:", mine["notes"][:1200]]
        if mine.get("code"):
            parts += ["", "Your controller from before (the last that ran cleanly):", "```python",
                      mine["code"][:3000], "```"]
        if done:
            parts += ["", "What you did so far:"] + [f"- {d}" for d in done[-5:]]
        if last_run:
            parts += ["", f"Your last run: {last_run}"]
        parts += ["", f"Steps left: {left}; runs left: {runs_left}. Reply with THINK: and then your commands."]
        return "\n".join(parts)

    def _arcade_notes(self, title: str, mine: dict, log: list[str]) -> tuple[str, str]:
        try:
            reply = self.model.chat([{"role": "system", "content": NOTES_PROMPT.format(
                title=title, notes=mine.get("notes") or "(none yet)",
                log="\n".join(log[-12:])[:2500] or "(nothing)")},
                {"role": "user", "content": "Your notes, then FELT."}])
        except Exception as exc:  # noqa: BLE001 - the session counts without its notes
            self.log.info("arcade notes failed: %s", exc)
            return "", ""
        text = self._clean(reply.content)
        felt = re.search(r"FELT\s*[:：]\s*(.+)", text)
        notes = re.split(r"\n\s*FELT\s*[:：]", text)[0].strip()
        return notes[:1200], (felt.group(1).strip()[:200] if felt else "")


def _eyes_part(screen: dict) -> str:
    """The desktop's own words about the numbered list (desk_prompt's notes), without its task-specific head."""
    full = desk_prompt(screen)
    if "scene" not in (screen or {}):
        return ""
    head = full.split("For example:", 1)[0]
    start = head.find("With the eyes on")
    return head[start:] if start >= 0 else ""

