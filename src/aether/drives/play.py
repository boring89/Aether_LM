"""Play (M30): puzzles, text adventures and chess, when Aether is alone and has time.

Taken in turn, at most every ``play_cooldown``:

- **Puzzles** (``puzzles.py``): made and checked here, so the judge is fair. Aether may reason or write a
  program (run with ``VM.Run``). The level goes up after two wins in a row and down after two losses.
- **Text adventures** (``VM.Story``: dfrotz in the VM, free games from the IF Archive): a session is
  up to ``story_moves`` commands. Aether keeps its own notes (map, items, ideas) from session to session.
  The commands are kept, so a game the VM lost (a restart) is replayed with the same seed.
- **Chess** (``VM.Chess``: Stockfish in the VM): a session is up to ``chess_moves`` of Aether's moves,
  chosen from the legal ones. Winning makes the engine stronger, losing twice in a row makes it weaker.

Each session is remembered, signed into the life log as ``played``, and counts as an outcome:
a solved puzzle or a won game goes better than expected, a lost one a little worse.
"""

from __future__ import annotations

import json
import re
import zlib
from pathlib import Path

from . import puzzles, reflex_games
from .making import VM_BOOT_WAIT

PLAYED = "Drives.Played"

PUZZLE_PROMPT = """You are Aether, solving a puzzle for fun. You may think it through briefly, or write a short
Python 3 program (standard library only) in a ```python block that prints the answer on its last line;
it will be run for you, with the puzzle's whole text already in the string variable PUZZLE. A program that
reads the numbers or letters from PUZZLE (instead of copying them in) works for every puzzle of this kind:
when it gets one right you keep it, and next time it is tried first.{kept}
End with one line:
ANSWER: <your answer>  (if you wrote a program, you may write ANSWER: PROGRAM)"""

KEPT_NOTE = """

You kept a program for this kind of puzzle ({record}). On this puzzle it answered "{given}", which is wrong.
Fix it (keep reading from PUZZLE), write a better one, or reason it out:
```python
{code}
```"""

DISTILL_PROMPT = """You are Aether. You got this puzzle right (your answer: {answer}). Now turn how you solved it
into a Python 3 program (standard library only) that solves EVERY puzzle of this kind: the puzzle's whole text
will be in the string variable PUZZLE; read the numbers or letters from it, never copy them in. It prints the
answer on its last line. It is tried on new puzzles of this kind; if it gets them right you keep it, and next
time it answers first. Write only the program, in one ```python block."""

REFLEX_PROMPT = """You are Aether, playing a reflex game by writing its controller: a Python 3 function act(state) that is
called every tick and returns your move. No one is in the loop while it plays: it has to react on its own. It runs
in your VM on a few rounds (the same first {fixed} every time, so you can compare, and {fresh} new ones).

The game: {rules}

You are at level {level} of 5. {record}
Write the whole controller in one ```python block (standard library only; define act(state); keep it short and
fast), then one line:
PLAN: <what you changed or tried, in a few words>"""

REFLEX_LAST = """Your controller now (best average at this level: {best}):
```python
{code}
```
How it did last time: {scores}{errors}
The last moments of its worst round (state, then its move):
{frames}"""

STORY_PROMPT = """You are Aether, playing the text adventure "{game}". You type short commands (look, north, take
lamp, open door, inventory, examine X, ...). Explore, try things, and remember what you learn.

Your notes so far:
{notes}

Your last moves this session (command -> what changed):
{recent}

Never repeat a command whose answer you already saw: if it changed nothing, do something else. Move
(north, south, east, west, up, down, in, out, enter X), take and examine things, open, read, try objects.
Do not open HELP, HINT or ABOUT menus: play the game itself.

Reply with exactly two lines:
THINK: <one sentence>
COMMAND: <the next command, a few words>"""

STORY_NOTES_PROMPT = """You are Aether. You just played a session of the text adventure "{game}".
Your notes before it:
{notes}

What happened in this session (your commands and the game's replies, shortened):
{log}

Write your notes for next time (at most 8 short lines: where you are, the map, items, open puzzles, ideas).
Then one line, written in Traditional Chinese (繁體中文), not English:
FELT: <一句繁體中文：這一回玩得怎麼樣>"""

CHESS_PROMPT = """You are Aether, playing chess as {color} against an engine. The board (uppercase = white):
{board}
Moves so far (UCI): {moves}
{check}
Legal moves for you (UCI): {legal}
{lessons}{look}
Before you choose: after your move, can one of your pieces be taken for nothing?

Reply with exactly two lines:
THINK: <one sentence>
MOVE: <one move from the legal list, in UCI like e2e4>"""


CHESS_AGAIN_PROMPT = """{why}
Choose again. Legal moves for you (UCI): {legal}

Reply with exactly two lines:
THINK: <one sentence>
MOVE: <one move from the legal list, in UCI like e2e4>"""

def _brief(said: str) -> str:
    """What to show the model of its own first answer when it is asked to choose again: its THINK and MOVE
    lines, not the whole reply. A long ramble sent back made the second request 8363 tokens, past the
    8192 context, and the 12-09 22:12 game failed."""
    lines = [l.strip() for l in said.splitlines() if re.match(r"\s*(THINK|MOVE)\s*[:：]", l)]
    return ("\n".join(lines) or said[-300:])[:400]


_MOVE = re.compile(r"MOVE\s*[:：]\s*([a-h][1-8][a-h][1-8][qrbn]?)")


class PlayMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.record``, ``self._did``, ``self.rng``."""

    play_cooldown = 2 * 3600.0
    play_retries = 2             # times the same game is tried again after a failure that was not its own
    play_retry_after = 20 * 60.0
    play_broken_rest = 24 * 3600.0  # 12-26: a game the guest refuses (BAD_REQUEST: a bug in it) rests this long
    # 12-13: longer sessions rather than more of them: more play for the same VM boots (the VM is the Mac's cost)
    story_moves = 16
    chess_moves = 12
    chess_max_plies = 300  # 12-11: the VM ends a game only on mate or stalemate; two weak sides could go on forever
    max_story_commands = 400
    story_rotate = 5     # 12-11 (the user's choice): after 5 sessions a story is put on the shelf, not dropped, and
                         # another game gets the turn; the shelved one is taken up again once every game has had one
    story_patience = 3   # sessions in a row with nothing new before a story is set aside (12-09: Colossal Cave
                         # held the turn for good, eight games on the shelf and one ever started)

    def _play(self) -> dict:
        if not self.inner.get("play"):
            self.inner["play"] = {"turn": 0, "puzzle": {"level": 1, "streak": 0, "won": 0, "lost": 0,
                                                                     "history": []},
                                              "story": None, "stories": [], "chess": None,
                                              "chess_record": {"won": 0, "lost": 0, "drawn": 0, "skill": 0,
                                                               "losses_in_row": 0}}
        return self.inner["play"]

    def should_play(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        return (self.clock() - self.inner["last_action"].get("play", 0.0) >= self.play_cooldown
                and bool(self._games()))

    def _games(self) -> list[str]:
        kinds = [k for k in self._all_games() if not self._resting(k)]
        return kinds or ["puzzle"]

    def _resting(self, kind: str) -> bool:
        since = (self._play().get("resting") or {}).get(kind)
        return since is not None and self.clock() - since < self.play_broken_rest

    def _all_games(self) -> list[str]:
        kinds = ["puzzle"]
        if self._can("VM.Story"):
            kinds.append("story")
        if self._can("VM.Chess"):
            kinds.append("chess")
        if self.reflex_on and self._can("VM.Run"):  # M43: the middle layer's first use
            kinds.append("reflex")
        if getattr(self, "arcade_on", False) and self._can("VM.Desktop"):  # M55: the real-time games
            kinds.append("arcade")
        return kinds

    def play_something(self) -> dict | None:
        self.inner["last_action"]["play"] = self.clock()
        play = self._play()
        kinds = self._games()
        kind = kinds[play["turn"] % len(kinds)]
        play["turn"] += 1
        try:
            result = {"puzzle": self._solve_puzzle, "story": self._play_story, "chess": self._play_chess,
                      "reflex": self._play_reflex, "arcade": getattr(self, "_play_arcade", None)}[kind]()
        except Exception as exc:  # noqa: BLE001 - a game that breaks must not stop the drives
            self.log.warning("play (%s) failed: %s", kind, exc)
            if str(exc).startswith("BAD_REQUEST"):
                # 12-26: the guest refused it: a bug there, not the VM or the model, so trying again in 20 min
                # only boots the VM for nothing (story, 12-24..26, while a fixed image waited). Rest it a day.
                play.setdefault("resting", {})[kind] = self.clock()
                play["failed"] = 0
                self.log.warning("play (%s) rests for %.0f h: the guest refused it", kind, self.play_broken_rest / 3600)
                return None
            result = None
        if result is None:
            # It did not get to play (the VM, the disk, the model): the same game keeps its turn and comes
            # back sooner. Before this the turn moved on, and a week could pass without one text adventure.
            play["failed"] = play.get("failed", 0) + 1
            if play["failed"] <= self.play_retries:
                play["turn"] -= 1
                self.inner["last_action"]["play"] = self.clock() - self.play_cooldown + self.play_retry_after
            else:
                play["failed"] = 0  # it keeps failing: let the other games have their turns
            return None
        play["failed"] = 0
        good = result.get("good")
        if good is not None:
            self.inner["outcomes"] = (self.inner["outcomes"] + [[1.0, 0.5] if good else [0.2, 0.5]])[-30:]
        self.request("Memory.Store", {"origin": "did", "text": result["memory"], "kind": "note", "importance": 0.35}).wait(30)
        if self.record:
            self.record("played", {k: v for k, v in result.items() if k not in ("memory",)})
        self._emit(PLAYED, {"kind": kind, "summary": result["memory"][:300]})
        self._did("play", f"played: {kind} ({result['memory'][:110]})", away=True)
        return result

    # ------------------------------------------------------------------ puzzles

    def _solve_puzzle(self) -> dict | None:
        state = self._play()["puzzle"]
        puzzle = puzzles.make(self.rng, None, state["level"])
        tried = self.attempt_puzzle(puzzle, learn=True)
        right = tried["right"]
        state["won" if right else "lost"] += 1
        state["streak"] = max(1, state["streak"] + 1) if right else min(-1, state["streak"] - 1)
        if state["streak"] >= 2 and state["level"] < 5:
            state["level"], state["streak"] = state["level"] + 1, 0
        elif state["streak"] <= -2 and state["level"] > 1:
            state["level"], state["streak"] = state["level"] - 1, 0
        state["history"] = (state["history"] + [{"time": self.clock(), "kind": puzzle.kind, "level": puzzle.level,
                                                 "right": right, "program": tried["program"],
                                                 "kept": tried["kept"]}])[-50:]
        how = "用我留下的程式" if tried["kept"] else ("用寫程式" if tried["program"] else "用推理")
        verdict = "答對了" if right else f"答錯了，正確答案是 {puzzle.answer}"
        return {"game": "puzzle", "kind": puzzle.kind, "level": puzzle.level, "good": right, "program": tried["program"],
                "kept": tried["kept"], "saved": tried["saved"], **({"look": tried["look"]} if "look" in tried else {}),
                "memory": f"我解了一題{_KIND_ZH.get(puzzle.kind, puzzle.kind)}謎題（難度 {puzzle.level}），{how}，"
                          f"{verdict}。" + ("我把這個程式留下來，下次同類的題目先用它。" if tried["saved"] else "")}

    def _run_puzzle_program(self, code: str, puzzle) -> str | None:
        """The last line ``code`` prints with ``PUZZLE`` set to the question; None if it could not run."""
        ran = self.request("VM.Run", {"name": "puzzle.py", "code": f"PUZZLE = {puzzle.question!r}\n{code}"}
                           ).wait(60 + VM_BOOT_WAIT)
        if not (ran.ok and isinstance(ran.value, dict)):
            return None
        out = str(ran.value.get("stdout", "")).strip()
        return out.splitlines()[-1].strip() if out else ""

    solver_versions = 2  # 12-27: per kind, the best first; a new one does not throw away one that works
    solver_checks = 2  # fresh puzzles of the same kind and level a program must also get right to be kept

    def _solvers(self, kind: str) -> list[dict]:
        """The programs kept for ``kind``, best first (12-27: a list; before, one program, kept as a dict)."""
        solvers = self._play()["puzzle"].setdefault("solvers", {})
        mine = solvers.get(kind)
        if isinstance(mine, dict):
            mine = solvers[kind] = [mine]
        return mine or []

    def _fresh_puzzles(self, kind: str, level: int) -> list:
        """Puzzles a kept program has not seen: the same kind and level, new numbers."""
        return [puzzles.MAKERS[kind](self.rng, level) for _ in range(self.solver_checks)] if kind in puzzles.MAKERS \
            else []

    def _general(self, code: str, puzzle) -> bool:
        """12-27: a program is kept only if it reads PUZZLE and also gets fresh puzzles of its kind right: of 15
        right programs to 12-27, 13 had copied the numbers in, and the one sudoku program kept went 1 right, 2
        wrong. A program that only knows one puzzle teaches nothing."""
        if "PUZZLE" not in code:
            return False
        for fresh in self._fresh_puzzles(puzzle.kind, puzzle.level):
            given = self._run_puzzle_program(code, fresh)
            if not (given and fresh.check(given)):
                return False
        return True

    def _keep_solver(self, puzzle, code: str) -> None:
        solvers = self._play()["puzzle"].setdefault("solvers", {})
        mine = [s for s in self._solvers(puzzle.kind) if s["code"] != code[:6000]]
        new = {"code": code[:6000], "won": 1, "lost": 0, "since": self.clock(), "level": puzzle.level}
        solvers[puzzle.kind] = ([new] + mine)[:self.solver_versions]

    def _distill(self, puzzle, given: str, text: str) -> str | None:
        """12-27: she got it right without a program that works for every puzzle: one more turn, to write one.
        It is kept only if it passes ``_general``. The code, or None."""
        try:
            reply = self.model.chat([{"role": "system", "content": DISTILL_PROMPT.format(answer=given[:80])},
                                     {"role": "user", "content": puzzle.question + "\n\nHow you solved it:\n"
                                                                 + text[-2000:]}])
        except Exception:  # noqa: BLE001
            return None
        block = re.search(r"```(?:python|py)?\s*\n(.*?)```", self._clean(reply.content), re.S)
        if not block:
            return None
        code = block.group(1)
        answered = self._run_puzzle_program(code, puzzle)
        if not (answered and puzzle.check(answered) and self._general(code, puzzle)):
            return None
        return code

    def attempt_puzzle(self, puzzle, learn: bool = True) -> dict:
        """M36: one try at ``puzzle``. The programs kept for its kind go first, best first; if they fail, the model
        sees the best and may fix it. A program that reads PUZZLE, gets it right and gets fresh puzzles of its kind
        right too is kept (only when ``learn``: the daily exam uses what is kept but adds nothing, so it measures
        and does not teach). 12-27: a right answer without such a program gets one more turn to write one."""
        mine = self._solvers(puzzle.kind)
        note = ""
        can_run = self._can("VM.Run")
        if mine and can_run:
            shown = None
            for kept in list(mine):
                given = self._run_puzzle_program(kept["code"], puzzle)
                if given is not None and given and puzzle.check(given):
                    if learn:
                        kept["won"] = kept.get("won", 0) + 1
                        mine.sort(key=lambda s: s.get("won", 0) - s.get("lost", 0), reverse=True)
                    return {"right": True, "given": given, "program": True, "kept": True, "saved": False}
                if given is not None and learn:
                    kept["lost"] = kept.get("lost", 0) + 1
                    if kept["lost"] >= 3 and kept["lost"] > kept.get("won", 0):
                        mine.remove(kept)  # more wrong than right: let it go
                if given is not None and shown is None:
                    shown = (kept, given)
            if shown:
                kept, given = shown
                note = KEPT_NOTE.format(record=f"right {kept.get('won', 0)} times, wrong {kept.get('lost', 0)}",
                                        given=given[:80], code=kept["code"][:3000])
        decoded = self._decode_look(puzzle) if learn else None  # not in the daily exam: it measures her alone
        reply = self.model.chat([{"role": "system", "content": PUZZLE_PROMPT.format(kept=note)
                                  + (decoded["text"] if decoded else "")},
                                 {"role": "user", "content": puzzle.question}])
        text = self._clean(reply.content)
        answer = re.search(r"ANSWER\s*[:：]\s*(.+)", text)
        given = answer.group(1).strip() if answer else ""
        program = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
        used_program = False
        if program and (not given or given.upper().startswith("PROGRAM")) and can_run:
            given = self._run_puzzle_program(program.group(1), puzzle) or ""
            used_program = True
        right = bool(given) and puzzle.check(given)
        saved = False
        if learn and right and can_run:
            code = program.group(1) if used_program and self._general(program.group(1), puzzle) else None
            if code is None:
                code = self._distill(puzzle, given, text)
            if code is not None:
                self._keep_solver(puzzle, code)
                saved = True
        out = {"right": right, "given": given, "program": used_program, "kept": False, "saved": saved}
        if decoded:  # how often her answer is her decoding look's first reading
            out["look"] = {"followed": " ".join(decoded["best"].lower().split()) in " ".join(given.lower().split()),
                           "best_right": puzzle.check(decoded["best"])}
        return out

    def _decode_look(self, puzzle) -> dict | None:
        """Her decoding look in the Spine, for a shifted message: the likeliest readings, shown as a suggestion;
        she still answers. None for other puzzles, or when the Spine cannot look."""
        if puzzle.kind != "cipher" or not self._can("Spine.Decode"):
            return None
        secret = puzzle.question.rsplit(":", 1)[-1].strip()
        try:
            result = self.request("Spine.Decode", {"text": secret, "top": 3}).wait(30)
        except Exception:  # noqa: BLE001 - the puzzle goes on without it
            return None
        readings = (result.value or {}).get("readings") if getattr(result, "ok", False) else None
        if not readings:
            return None
        lines = "\n".join(f"- shift {r['shift']}: \"{r['text']}\" (looks like English: {r['score']:+.1f})"
                          for r in readings)
        return {"best": readings[0]["text"],
                "text": "\n\nYour own decoding look tried every shift; the readings most like English (a "
                        "suggestion, the answer is yours):\n" + lines}

    # ------------------------------------------------------------------ reflex games (M43, the middle layer)

    reflex_on = False  # on in the app with the VM (AETHER_REFLEX)
    reflex_fixed = (1, 2, 3, 4, 5)  # the rounds played every time, so two controllers compare
    reflex_fresh = 2
    REFLEX_LEVEL_UP = 80.0  # an average this high, twice in a row, takes the game a level up

    def _reflex_program(self, game: str, level: int, code: str, seeds: list[int]) -> str:
        engine = (Path(__file__).with_name("reflex_games.py")).read_text()
        return (f"{engine}\n\n# ---- her controller\n{code}\n\n# ---- the rounds\nimport json as _json\n"
                f"_r = play({game!r}, {level}, {seeds!r}, act)\n"
                "_worst = min(_r, key=lambda r: r['score'])\n"
                "for _x in _r:\n    if _x is not _worst: _x.pop('end', None)\n"
                "print(_json.dumps(_r)[:7000])\n")

    def _play_reflex(self) -> dict | None:
        """One round of a reflex game: she writes or improves the controller, it plays on its own in the VM, and a
        better one is kept as hers. Two averages of REFLEX_LEVEL_UP in a row take the game a level up."""
        play = self._play()
        state = play.setdefault("reflex", {"turn": 0, "games": {}})
        names = sorted(reflex_games.GAMES)
        game = names[state["turn"] % len(names)]
        mine = state["games"].setdefault(game, {"level": 1, "code": None, "best": None, "last": None, "streak": 0,
                                                "rounds": 0})
        level = mine["level"]
        record = "You have no controller for it yet: write your first." if not mine["code"] else REFLEX_LAST.format(
            best=mine["best"], code=mine["code"][:3000],
            scores=", ".join(f"{r['score']:.0f}" for r in (mine["last"] or {}).get("rounds", [])) or "not yet",
            errors=("; errors: " + "; ".join(sorted({r["error"] for r in mine["last"]["rounds"] if r.get("error")}))
                    if mine.get("last") and any(r.get("error") for r in mine["last"]["rounds"]) else ""),
            frames=json.dumps((mine.get("last") or {}).get("worst_end") or [], ensure_ascii=False)[:1500])
        reply = self.model.chat([{"role": "system", "content": REFLEX_PROMPT.format(
            fixed=len(self.reflex_fixed), fresh=self.reflex_fresh, rules=reflex_games.GAMES[game].RULES,
            level=level, record=record)}, {"role": "user", "content": f"Your controller for {game}, level {level}."}])
        text = self._clean(reply.content)
        block = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
        plan = re.search(r"PLAN\s*[:：]\s*(.+)", text)
        if not block or "def act" not in block.group(1):
            return None  # nothing to run: the turn comes back
        code = block.group(1)[:6000]
        seeds = list(self.reflex_fixed) + [self.rng.randint(100, 10 ** 6) for _ in range(self.reflex_fresh)]
        ran = self.request("VM.Run", {"name": f"reflex_{game}.py",
                                      "code": self._reflex_program(game, level, code, seeds)}).wait(60 + VM_BOOT_WAIT)
        if not (ran.ok and isinstance(ran.value, dict)):
            return None
        out = str(ran.value.get("stdout", "")).strip().splitlines()
        try:
            rounds = json.loads(out[-1]) if out else None
        except ValueError:
            rounds = None
        if not isinstance(rounds, list) or not rounds:
            why = (str(ran.value.get("stderr", "")).strip().splitlines() or ["no output"])[-1][:200]
            rounds = [{"seed": s, "score": 0.0, "error": why} for s in seeds]
        state["turn"] += 1
        mine["rounds"] += 1
        fixed = [r["score"] for r in rounds if r["seed"] in self.reflex_fixed]
        average = round(sum(r["score"] for r in rounds) / len(rounds), 1)
        on_fixed = round(sum(fixed) / len(fixed), 1) if fixed else average
        kept = mine["best"] is None or on_fixed > mine["best"]
        if kept:
            mine["code"], mine["best"] = code, on_fixed
        worst = min(rounds, key=lambda r: r["score"])
        mine["last"] = {"rounds": [{k: r.get(k) for k in ("seed", "score", "error")} for r in rounds],
                        "worst_end": worst.get("end"), "plan": (plan.group(1).strip() if plan else "")[:200]}
        mine["streak"] = mine["streak"] + 1 if average >= self.REFLEX_LEVEL_UP else 0
        up = mine["streak"] >= 2 and level < 5
        if up:  # a new level: its own best, starting from the controller she has
            mine["level"], mine["streak"], mine["best"] = level + 1, 0, None
        zh = {"catch": "接水果", "lander": "降落"}.get(game, game)
        return {"game": "reflex", "name": game, "level": level, "average": average, "fixed": on_fixed,
                "kept": kept, "up": up, "errors": sum(1 for r in rounds if r.get("error")), "good": kept,
                "memory": f"我寫了{zh}遊戲的控制程式（難度 {level}），它自己玩了 {len(rounds)} 回合，平均 {average:.0f} 分"
                          + ("，比之前好，我留下它" if kept and mine["rounds"] > 1 else "，我留下它" if kept else
                             f"，沒比我留下的那個（{mine['best']}）好")
                          + ("，升到下一級" if up else "") + "。"
                          + (f" 這次我想的是：{mine['last']['plan']}" if mine["last"]["plan"] else "")}

    # ------------------------------------------------------------------ text adventures

    def _story_call(self, **params):
        result = self.request("VM.Story", params).wait(120 + VM_BOOT_WAIT)
        if not result.ok:
            raise RuntimeError(f"{result.code} {result.message}")
        return result.value

    def _new_story(self, play: dict) -> dict | None:
        games = self._story_call(action="games").get("games", [])
        shelf = play.setdefault("shelf", {})
        played = {s["game"] for s in play["stories"]} | set(shelf)
        fresh = [g for g in games if g not in played]
        if not fresh and shelf:  # every game has had a turn: take up the one shelved longest ago
            game = min(shelf, key=lambda g: shelf[g].get("shelved", 0))
            story = shelf.pop(game)
            story.update(ended=False, paused=False, stale=0, since=story["sessions"])
            self._resume_story(story)
            play["story"] = story
            return story
        fresh = fresh or games
        if not fresh:
            return None
        game = "Advent.z5" if "Advent.z5" in fresh and not played else self.rng.choice(fresh)  # the classic first
        story = {"game": game, "seed": self.rng.randint(1, 9999), "commands": [], "notes": "(none yet)",
                 "sessions": 0, "score": None, "last": "", "ended": False}
        story["last"] = self._story_call(action="start", game=game, seed=story["seed"]).get("text", "")[-1500:]
        play["story"] = story
        return story

    def _resume_story(self, story: dict) -> None:
        """The VM lost the game (a restart): start it again with the same seed and replay the commands, in one
        request (12-11: one request per command hit the 60-a-minute budget once a game had 60 commands, and
        the story could not go on after any restart)."""
        text = self._story_call(action="replay", game=story["game"], seed=story["seed"],
                                commands=list(story["commands"])).get("text", "")
        story["last"] = text[-1500:] or story["last"]

    def _play_story(self) -> dict | None:
        play = self._play()
        story = play["story"]
        if story is None or story["ended"]:
            if story is not None and story.get("paused"):
                play.setdefault("shelf", {})[story["game"]] = {**story, "transcript": [], "shelved": self.clock()}
            elif story is not None:
                play["stories"] = (play["stories"] + [{**{k: story[k] for k in ("game", "sessions", "score")},
                                                       "set_aside": story.get("set_aside", False)}])[-20:]
            story = self._new_story(play)
            if story is None:
                return None
        log, screen, moves = [], story["last"], []
        seen = set(story.setdefault("seen", []))
        score_before, new_places = story["score"], 0
        turns = _moves(screen)
        for _ in range(self.story_moves):
            recent = "\n".join(f"{c} -> {_squeeze(_strip_status(t))[:120]}" for c, t in moves[-6:]) or "(none yet)"
            reply = self.model.chat([
                {"role": "system", "content": STORY_PROMPT.format(game=_title(story["game"]), notes=story["notes"],
                                                                  recent=recent)},
                {"role": "user", "content": f"The game says:\n{screen[-1500:]}"}])
            command = re.search(r"COMMAND\s*[:：]\s*(.+)", self._clean(reply.content))
            command = (command.group(1).strip().strip("`\"' ") if command else "look")[:80] or "look"
            try:
                answer = self._story_call(action="send", command=command)
            except RuntimeError as exc:
                if "NO_GAME" not in str(exc):
                    raise
                self._resume_story(story)
                answer = self._story_call(action="send", command=command)
            screen = answer.get("text", "")
            story["commands"] = (story["commands"] + [command])[-self.max_story_commands:]
            moves.append((command, screen))
            log.append(f"> {command}\n{_squeeze(screen)[:300]}")
            mark = zlib.crc32(_squeeze(_strip_status(screen))[:200].encode())
            # Only a command the game took counts: each misunderstood one has its own error text ("I only
            # understood you as far as wanting to use lamp" / "...use."), and a stuck story looked busy (12-10:
            # 4 sessions at 36 points, stale 0). Games with a move counter do not advance it for those.
            took = _moves(screen)
            counted = took is None or turns is None or took > turns
            if took is not None:
                turns = took
            if counted and mark not in seen:
                seen.add(mark)
                new_places += 1
            score = re.search(r"Score:\s*(-?\d+)", screen)
            if score:
                story["score"] = int(score.group(1))
            if not answer.get("running", True) or re.search(r"\*\*\*.*(died|end|won|over).*\*\*\*|RESTART, RESTORE",
                                                            screen, re.I):
                story["ended"] = True
                break
        story["last"] = screen[-1500:]
        story["sessions"] += 1
        story["transcript"] = [entry[:600] for entry in log][-max(14, self.story_moves):]  # for `aether top` (12-09)
        story["seen"] = list(seen)[-400:]
        progressed = new_places >= 3 or (story["score"] or 0) > (score_before or 0)
        story["stale"] = 0 if progressed else story.get("stale", 0) + 1
        if not story["ended"] and story["stale"] >= self.story_patience:
            story["ended"] = story["set_aside"] = True  # stuck: put it down, another game gets the turn
        elif not story["ended"] and story["sessions"] - story.get("since", 0) >= self.story_rotate:
            story["ended"] = story["paused"] = True  # its turn is over for now: shelved, to come back to
        notes = self._clean(self.model.chat([
            {"role": "system", "content": STORY_NOTES_PROMPT.format(game=_title(story["game"]), notes=story["notes"],
                                                                    log="\n".join(log)[-6000:])},
            {"role": "user", "content": "Your notes, then FELT."}]).content)
        felt = re.search(r"FELT\s*[:：]\s*(.+)", notes)
        story["notes"] = re.sub(r"FELT\s*[:：].*", "", notes).strip()[:900] or story["notes"]
        feeling = self._hant(felt.group(1).strip()) if felt else ""
        ending = ("，卡住好幾回了，先把它放下，下次換一個遊戲" if story.get("set_aside")
                  else "，玩了好幾回，先收起來，下次換一個遊戲，之後再回來" if story.get("paused")
                  else "，遊戲結束了" if story["ended"] else "")
        return {"game": "story", "title": story["game"], "session": story["sessions"], "moves": len(log),
                "score": story["score"], "ended": story["ended"], "good": None,
                "memory": f"我玩了文字冒險《{_title(story['game'])}》第 {story['sessions']} 回，走了 {len(log)} 步"
                          + (f"，分數 {story['score']}" if story["score"] is not None else "") + ending
                          + (f"。{feeling}" if feeling else "。")}

    # ------------------------------------------------------------------ chess

    def _play_chess(self) -> dict | None:
        play = self._play()
        record = play["chess_record"]
        game = play["chess"]
        if game is None:
            color = "white" if (record["won"] + record["lost"] + record["drawn"]) % 2 == 0 else "black"
            game = play["chess"] = {"moves": [], "color": color, "skill": record["skill"]}
            if color == "black":  # the engine opens
                first = self._chess([], engine=True, skill=game["skill"])
                game["moves"] = [first["reply"]]
        state = self._chess(game["moves"], engine=False)
        if not state["over"] and state.get("turn") not in (None, game["color"]):
            # a session cut off after its move and before the engine's reply: the engine moves first. Without
            # this Aether went on playing the engine's pieces (12-09, after a restart at 22:53)
            state = self._chess(game["moves"], engine=True, skill=game["skill"])
            if state.get("reply"):
                game["moves"].append(state["reply"])
        for _ in range(self.chess_moves):
            if state["over"]:
                break
            lessons = play.get("chess_lessons") or []
            look = self._chess_look(game)
            ask = [{"role": "system", "content": CHESS_PROMPT.format(
                color=game["color"], board=state["board"], moves=" ".join(game["moves"][-20:]) or "(none)",
                check="You are in check." if state["check"] else "", legal=" ".join(state["legal"]),
                lessons=("What you learned from earlier games:\n" + "\n".join(f"- {l}" for l in lessons[-3:])
                         if lessons else ""),
                look=look["text"] if look else "")},
                   {"role": "user", "content": "Your move."}]
            said = self._clean(self.model.chat(ask).content)
            move = _MOVE.search(said)
            mine = move.group(1) if move and move.group(1) in state["legal"] else None
            judged = self._judge_move(game, mine) if mine else None
            game.setdefault("blunders", 0)
            why = None
            if mine is None:
                why = "That is not a move from the legal list."
            elif judged and judged["drop"] >= self.chess_warn_drop and len(state["legal"]) > 1:
                # look before you move: a strong engine says what this move gives away (M30)
                why = (f"Careful: {mine} loses about {judged['drop'] / 100:.0f} pawn(s) of material or position; the "
                       f"engine would answer {judged['answer'] or 'strongly'}.")
            if why:
                again = self._clean(self.model.chat(ask + [
                    {"role": "assistant", "content": _brief(said)},
                    {"role": "user", "content": CHESS_AGAIN_PROMPT.format(why=why, legal=" ".join(state["legal"]))}
                ]).content)
                second = _MOVE.search(again)
                if second and second.group(1) in state["legal"]:
                    if second.group(1) != mine:
                        game["second_thoughts"] = game.get("second_thoughts", 0) + 1
                        mine = second.group(1)
                        judged = self._judge_move(game, mine)
                elif mine is None:
                    game["blunders"] += 1  # it named no legal move twice: one is chosen for it
                    mine = self.rng.choice(state["legal"])
                    judged = self._judge_move(game, mine)
            thought = re.search(r"THINK\s*[:：]\s*(.+)", again if why else said)
            game["thoughts"] = (game.get("thoughts") or []) + [{  # for `aether top` (12-09)
                "ply": len(game["moves"]) + 1, "move": mine, "think": (thought.group(1).strip() if thought else "")[:200],
                "warned": bool(why), "drop": judged["drop"] if judged else None}]
            if judged:
                game["log"] = (game.get("log") or []) + [{"ply": len(game["moves"]) + 1, "move": mine,
                                                         "drop": judged["drop"], "better": judged["better"]}]
            if look:  # M43 S6: how often her choice is her look-ahead's first
                seen = game.setdefault("look", {"asked": 0, "followed": 0})
                seen["asked"] += 1
                seen["followed"] += int(mine == look["best"])
            game["moves"].append(mine)
            state = self._chess(game["moves"], engine=True, skill=game["skill"])
            game["board"] = state.get("board", game.get("board"))
            if state.get("reply"):
                game["moves"].append(state["reply"])
        if not state["over"]:
            return {"game": "chess", "moves": len(game["moves"]), "over": False, "good": None,
                    "look": game.get("look"),
                    "memory": f"我和引擎下西洋棋（我執{'白' if game['color'] == 'white' else '黑'}，引擎等級 "
                              f"{game['skill']}），目前走到第 {len(game['moves']) // 2 + 1} 回合，棋局還在進行。"}
        mated_side = state["turn"]  # the side to move has no move
        if state["result"] == "checkmate":
            won = mated_side != game["color"]
            outcome = "won" if won else "lost"
        else:
            won, outcome = None, "drawn"
        record[outcome] += 1
        if outcome == "won":
            record["skill"], record["losses_in_row"] = min(20, record["skill"] + 1), 0
        elif outcome == "lost":
            record["losses_in_row"] += 1
            if record["losses_in_row"] >= 2:
                record["skill"], record["losses_in_row"] = max(0, record["skill"] - 1), 0
        play["chess"] = None
        play["chess_last"] = {**{k: game.get(k) for k in ("moves", "color", "skill", "thoughts", "board")},
                              "result": outcome, "ended": self.clock()}
        words = {"won": "我贏了", "lost": "我輸了", "drawn": "和棋"}[outcome]
        lesson = self._chess_lesson(game)
        if lesson:
            play["chess_lessons"] = ((play.get("chess_lessons") or []) + [lesson])[-6:]
            words += "。覆盤：" + lesson
        return {"game": "chess", "moves": len(game["moves"]), "over": True, "result": outcome, "good": won,
                "look": game.get("look"),
                "memory": f"一盤西洋棋下完了（我執{'白' if game['color'] == 'white' else '黑'}，引擎等級 "
                          f"{game['skill']}，共 {len(game['moves'])} 步）：{words}。戰績 {record['won']} 勝 "
                          f"{record['lost']} 負 {record['drawn']} 和。"}

    chess_warn_drop = 200  # centipawns: a move that gives away two pawns' worth gets a second look
    chess_look_seconds = 3.0

    def _chess_look(self, game: dict) -> dict | None:
        """M43 S6 (docs/m43.md §3, planner 2): her own look-ahead in the Spine, before she chooses. A suggestion
        only: the best few moves with their scores and expected lines; the 9B still picks. None when the Spine
        cannot look (not there, or the moves cannot be followed)."""
        if not self._can("Spine.Look"):
            return None
        try:
            result = self.request("Spine.Look", {"moves": list(game["moves"]), "top": 3,
                                                 "seconds": self.chess_look_seconds}).wait(30)
        except Exception:  # noqa: BLE001 - the game goes on without it
            return None
        seen = result.value if getattr(result, "ok", False) else None
        if not seen or not seen.get("moves") or not seen.get("depth"):
            return None
        lines = [f"- {m['move']}: {m['says']}, expecting {' '.join(m['line'])}" for m in seen["moves"]]
        return {"best": seen["moves"][0]["move"],
                "text": f"\nYour own look-ahead (it searched {seen['depth']} moves deep; a suggestion, the choice "
                        f"is yours):\n" + "\n".join(lines) + "\n"}

    def _judge_move(self, game: dict, move: str) -> dict | None:
        """How much ``move`` gives away, by a strong engine: the drop in centipawns from Aether's side, the
        engine's answer to it and what the engine would have played instead. None if it cannot be judged
        (an older guest agent, a VM error): the game goes on without the advice."""
        try:
            result = self.request("VM.Chess", {"moves": game["moves"] + [move], "judge": 2}).wait(60 + VM_BOOT_WAIT)
            evals = result.value["evals"] if result.ok else None
        except Exception:  # noqa: BLE001
            evals = None
        if not evals or len(evals) < 2 or evals[0].get("white") is None or evals[1].get("white") is None:
            return None
        side = 1 if game["color"] == "white" else -1
        before, after = (max(-2000, min(2000, side * e["white"])) for e in evals)
        return {"drop": max(0, before - after), "answer": evals[1].get("best"), "better": evals[0].get("best")}

    def _chess_lesson(self, game: dict) -> str:
        """The worst move of a game, in a sentence: what Aether takes into the next one."""
        log = [entry for entry in game.get("log") or [] if entry["drop"] >= self.chess_warn_drop]
        if not log:
            return ""
        worst = max(log, key=lambda entry: entry["drop"])
        better = f"，當時引擎會走 {worst['better']}" if worst.get("better") and worst["better"] != worst["move"] else ""
        return (f"第 {(worst['ply'] + 1) // 2} 手 {worst['move']} 是我最差的一步，約損失 {worst['drop'] / 100:.0f} 兵"
                f"{better}；這盤共有 {len(log)} 步明顯失誤。")

    def _chess(self, moves: list[str], engine: bool, skill: int = 0) -> dict:
        result = self.request("VM.Chess", {"moves": moves, "engine": engine, "skill": skill}).wait(120 + VM_BOOT_WAIT)
        if not result.ok:
            raise RuntimeError(f"{result.code} {result.message}")
        state = result.value
        if not state.get("over"):
            # the draws the VM does not call (12-11): the fifty-move rule, from the FEN's half-move clock, and a
            # cap on the length of a game. A draw is any result but checkmate (see _play_chess).
            fields = str(state.get("fen") or "").split()
            clock = int(fields[4]) if len(fields) > 4 and fields[4].isdigit() else 0
            plies = len(moves) + (1 if state.get("reply") else 0)
            if clock >= 100 or plies >= self.chess_max_plies:
                state = {**state, "over": True, "legal": [],
                         "result": "fifty-move rule" if clock >= 100 else "too long"}
        return state


_KIND_ZH = {"number": "數論", "sequence": "數列", "cipher": "密碼", "logic": "邏輯", "sudoku": "數獨"}


def _title(game: str) -> str:
    return re.sub(r"\.(z\d|zblorb)$", "", game)


def _moves(screen: str) -> int | None:
    """The game's own move counter from its status line, if it shows one."""
    found = re.search(r"Moves:\s*(\d+)", screen or "")
    return int(found.group(1)) if found else None


def _strip_status(text: str) -> str:
    """Without the status line (room, score, moves) and the prompt: what the command really answered."""
    return "\n".join(l for l in text.splitlines() if not re.search(r"Score:\s*-?\d+\s+Moves:", l)
                     and l.strip() != ">")


def _squeeze(text: str) -> str:
    return re.sub(r"\n\s*\n+", "\n", text).strip()

