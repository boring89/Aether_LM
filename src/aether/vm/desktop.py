"""The VM's desktop, used like a person (M39, 12-13): what ``VM.Desktop`` does, on the host side.

Aether operates the workshop VM's X11 desktop (Xvfb 1024x768, openbox, mousepad and xterm) with the guest ops
its deployed agent already has (the G16's golden image was made before ``fs.sync``): ``display.capture``,
``hid.key``, ``hid.type``, ``hid.click``, ``app.launch`` and ``fs.*``. Nothing here needs a newer guest.

- **It sees text, not pixels.** Every screen is read here with on-device OCR (macOS Vision, cached by the image's
  hash) and handed back as numbered lines, so the model's part is a cheap text-only call.
- **It clicks on text, never on coordinates.** A click names the text; ``find_text`` finds its box on a fresh
  capture. ``VM.Desktop`` has no x or y parameter at all.
- **The terminal is guarded.** xterm gives a bash with no rlimits (unlike ``py.run``), so in xterm every line
  is checked as a whole before a byte of it is typed (``Desk`` keeps the line being typed), and only plain file
  commands pass (``shell_problem``). A terminal is opened only on a fresh desktop, so nothing written earlier in
  the same boot (a ~/.bashrc by a program, a save dialog) can run in it.
"""

from __future__ import annotations

import base64
import itertools
import logging
import re
import shlex
import time
from typing import Callable

from ..perception.eyes import change as eyes_change
from ..perception.eyes.change import BLINKER_SIDE, Blinkers, compare, crowded, diff_boxes, filter_diff, hamming
from ..perception.eyes.rules import centre, holds, meet
from ..perception.eyes.vocab import name_from
from .machine import VMError

log = logging.getLogger(__name__)

APPS = ("mousepad", "xterm")
# M55 (docs/m55.md): the games the user agreed to (12-23), offered only with the arcade on (the image has them)
GAMES = ("frozen-bubble", "chromium-bsu", "pingus", "xmoto", "supertux", "hedgewars")
ACTIONS = ("open", "look", "key", "type", "click", "read", "close", "name", "run")
RUN_SECONDS = 20     # a controller's run at most (the guest's call has 30 s)
RUN_FPS = 10
# the deployed agent's keys (agent.py KEYS), or one character; nothing else reaches the guest
DESK_KEYS = ("Enter", "Backspace", "Ctrl+S", "Ctrl+N", "Ctrl+A", "Ctrl+Q", "Escape", "Tab")
GAME_KEYS = ("Left", "Right", "Up", "Down", "Space")   # M55: only in a game (the new agent has them)
DESK_PATH = re.compile(r"desk/[A-Za-z0-9_-]{1,40}\.txt")
MAX_TYPE = 400       # characters per type: the guest's xdotool has 15 s, at 12 ms a character
MAX_SEEDS = 3        # files an open may put in place first, each at most MAX_SEED_CHARS
MAX_SEED_CHARS = 2000
MAX_LINES = 60       # screen lines handed back
MAX_LINE = 100       # characters of each
# the ops the G16's deployed guest agent has (8a4a0b0): VM.Desktop sends nothing else
DEPLOYED_OPS = frozenset({"ping", "display.capture", "hid.key", "hid.type", "hid.move", "hid.button", "hid.click",
                          "app.launch", "fs.read", "fs.write", "fs.list", "fs.mkdir", "py.run", "if.games",
                          "if.start", "if.send", "if.stop", "chess.play", "chess.review"})
ARCADE_OPS = frozenset({"game.start", "game.stop", "game.status", "arcade.run"})   # M55's image
# keys after which the screen is expected to change (a dialog, a new document, a saved title): wait for it
SETTLE_KEYS = ("Enter", "Ctrl+S", "Ctrl+N", "Ctrl+Q")
DISCARD = ("Don't Save", "Close without Saving", "Discard")
# M40 (12-13): the eyes
MAX_ELEMENTS = 60
RING = 8              # screens kept for CLICK #n: 2 a click, 3 commands a reply
EYES_FAILS = 3        # failures in a row before the eyes rest
EYES_REST = 600.0
REMATCH_RADIUS = 24   # a thing with no text is the same thing within this many pixels
WHOLE = 0.25          # 12-13 (review): a difference over this much of the frame changed everything
CELL = re.compile(r"r(\d{1,2})c(\d{1,2})")   # a board's cell, as the view names it (r1c1 is the top left)

Reader = Callable[[bytes, int, int], list]


def printable(text: str) -> bool:
    """Plain ASCII and newlines only: xdotool's keysym remapping garbles the rest, and a tab would complete."""
    return all(32 <= ord(c) < 127 or c == "\n" for c in text)


# ---------------------------------------------------------------------------
# The screen as text, and finding text on it
# ---------------------------------------------------------------------------

def read_screen(png: bytes, width: int, height: int) -> list[tuple[str, int, int, int]]:
    """OCR lines of a capture as (text, left, centre y, width) in pixels (``hal.components.read_pixels``)."""
    from ..hal.components import read_pixels
    from ..hal.devices import Frame
    return read_pixels(Frame(kind="pixels", width=width, height=height, number=0, image=png))


def screen(raw: dict, lines: list) -> dict:
    """What the caller sees of a capture: the window title, the frame number and the OCR lines in reading order."""
    return {"focus": str(raw.get("focus") or ""), "frame": raw.get("frame"),
            "lines": [{"text": str(t)[:MAX_LINE], "x": int(x), "y": int(y), "w": int(w)}
                      for t, x, y, w in lines[:MAX_LINES]]}


def squash(text: str) -> str:
    """Text as compared for a click: case folded, curly apostrophes made straight, underscores dropped (OCR
    reads an underline mnemonic as one: ``_Save``), runs of spaces made one."""
    text = text.replace("’", "'").replace("‘", "'").replace("_", "").casefold()
    return re.sub(r"\s+", " ", text).strip()


# 12-13: words that turn the label after them into its opposite ("Don't Save"; "Dont" as OCR may drop the
# apostrophe): a click on "Save" never lands there, however OCR split the line
NEGATIONS = ("n't ", "dont ")


def _matches(line: str, needle: str, rank: int) -> list[float]:
    """Where ``needle`` is in ``line`` at this rank, as the fraction of the line at the match's centre. Below a
    whole line, a place right after a negation is not a match unless the needle starts with one too."""
    if rank == 0:
        return [0.5] if squash(line) == squash(needle) else []
    if rank == 3:
        hay, pin = squash(line).replace(" ", ""), squash(needle).replace(" ", "")
    else:
        hay, pin = squash(line), squash(needle)
    if not pin:
        return []
    if rank == 1:
        spans = [m.span() for m in re.finditer(r"(?<![\w'])" + re.escape(pin) + r"(?![\w'])", hay)]
    else:
        spans, start = [], hay.find(pin)
        while start != -1:
            spans.append((start, start + len(pin)))
            start = hay.find(pin, start + 1)
    negations = NEGATIONS + tuple(n.rstrip() for n in NEGATIONS)  # OCR may also join the two words
    if not pin.startswith(negations):
        spans = [(a, b) for a, b in spans if not hay[:a].endswith(negations)]
    return [(a + b) / 2 / max(1, len(hay)) for a, b in spans]


def find_text(lines: list, text: str, occurrence: int = 1) -> tuple[int, int]:
    """The pixel centre of the ``occurrence``-th place ``text`` is shown, best kind of match first.

    Ranks: a whole line; a whole word or phrase; a part of a word; the same ignoring spaces. Places are counted
    only within the best rank found. x is estimated within the line, as ``hal.locate`` does.

    In Mousepad's quit dialog "Don't Save" comes before "Save" in reading order. When OCR reads the buttons as
    separate lines, the whole-line rank finds the button. 12-13: when it merges the row into one line ("Don't
    Save   Cancel   Save"), the word boundary alone would still find the end of "Don't Save" first, so below a
    whole line no place right after a negation counts (``NEGATIONS``); "Save" is then the last word."""
    if not str(text).strip():
        raise VMError("INVALID_TEXT", "the text to click is empty")
    for rank in range(4):
        found = [(left + width * at, y) for line, left, y, width in lines for at in _matches(line, text, rank)]
        if found:
            if occurrence > len(found):
                break
            x, y = found[occurrence - 1]
            return round(x), round(y)
    raise VMError("NOT_ON_SCREEN", f"{str(text)[:60]!r} is not on the screen")


# ---------------------------------------------------------------------------
# The terminal's guard
# ---------------------------------------------------------------------------

COMMANDS = frozenset({"echo", "printf", "cat", "ls", "wc", "sort", "uniq", "head", "tail", "grep", "tr", "cut",
                      "mkdir", "touch", "cp", "mv", "pwd", "cd", "clear"})
READERS = frozenset({"cat", "sort", "uniq", "head", "tail", "grep", "wc", "tr", "cut"})  # read stdin with no file
# 12-13: "#" too (shlex would read the rest of a word as a comment where bash does not), and the glob
# characters "[" and "?" (an older bash expands ".?" or ".[.]" to "..")
FORBIDDEN = set("$!\\~{}();&`<\t#[?")
# short options that take a value, the rest of their word or else the next word (so it is not a file)
OPTION_VALUES = {"head": "nc", "tail": "nc", "cut": "dfcb", "sort": "ktSo", "grep": "efmABC", "uniq": "fsw"}
PATTERN_OPTIONS = "ef"  # grep's options that give the pattern, so its first word is a file


def shell_partial_problem(line: str) -> str | None:
    """What is wrong with a line being typed, before its end: characters that are never allowed."""
    bad = sorted(set(line) & FORBIDDEN)
    if bad:
        return f"not allowed in the terminal: {' '.join(bad)}"
    if ".." in line:
        return "not allowed in the terminal: .. (stay in the world's folder)"
    return None


def shell_problem(line: str) -> str | None:
    """Why a whole terminal line may not run, or None.

    The shell there has no limits, and no Ctrl+C or Ctrl+D can be sent, so a line passes only as a pipeline of
    plain file commands (``COMMANDS``) inside the world's folder: no expansions, no command lists, no
    subshells, no absolute or parent paths, no long options. The first command must name a file to read (a
    command reading the keyboard would wait for ever); ``tr`` cannot be first and ``tail`` cannot follow."""
    problem = shell_partial_problem(line)
    if problem:
        return problem
    if not line.strip():
        return None
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars="|>")
        lexer.whitespace_split = True
        lexer.commenters = ""  # 12-13: bash starts a comment only at a word's start; "#" is refused anyway
        tokens = list(lexer)
    except ValueError as exc:
        return f"cannot read the line: {exc}"
    pipeline, part = [], []
    for token in tokens:
        if token == "|":
            pipeline.append(part)
            part = []
        elif token in (">", ">>") or not set(token) & set("|>"):
            part.append(token)
        else:
            return f"not allowed in the terminal: {token}"
    pipeline.append(part)
    for index, part in enumerate(pipeline):
        if not part:
            return "an empty command in the pipeline"
        problem = _command_problem(part, first=index == 0)
        if problem:
            return problem
    return None


def _option_value(command: str, token: str) -> int | None:
    """Where in a short-option word the first option that takes a value is, as getopt reads it, or None. 12-13:
    in ``-ce`` the ``e`` takes the next word (grep -c -e apple), so that word is no file; in ``-eapple`` it
    takes the rest of its own word."""
    takes = OPTION_VALUES.get(command, "")
    return next((i for i, c in enumerate(token) if i and c in takes), None)


def _command_problem(part: list[str], first: bool) -> str | None:
    command, args = part[0], part[1:]
    if command not in COMMANDS:
        return f"{command}: not a command the terminal allows (allowed: {', '.join(sorted(COMMANDS))})"
    files, skip, redirect, pattern = [], False, False, False
    for token in args:
        if token.startswith("/"):
            return f"{token}: only paths inside the world's folder"
        if token == "-":
            return "- (the keyboard) cannot be read in the terminal"
        if redirect:
            redirect = False
            continue
        if token in (">", ">>"):
            redirect = True
            continue
        if skip:
            skip = False
            continue
        if token.startswith("--"):
            return f"{token}: use short options"
        if token.startswith("-") and len(token) > 1:
            if command == "tail" and set(token) & set("fF"):
                return "tail -f waits for ever"
            if command == "cd":
                return "cd: only into a folder"
            if command == "printf":
                # 12-13: bash's printf -v sets a variable (PROMPT_COMMAND runs before every prompt)
                return "printf: no options in the terminal"
            value = _option_value(command, token)
            if value is not None:
                skip = value == len(token) - 1
                pattern = pattern or command == "grep" and token[value] in PATTERN_OPTIONS
            continue
        if "*" in token and re.search(r"(^|/)\.[^/]*\*", token):
            return f"{token}: no wildcards on names starting with . (stay in the world's folder)"
        files.append(token)
    if redirect:
        return "> needs a file name"
    if command == "cd" and len(files) != 1:
        return "cd needs exactly one folder (inside the world)"
    if first and command == "tr":
        return "tr reads only from a pipe: start with cat <file> |"
    if first and command in READERS:
        needed = 2 if command == "grep" and not pattern else 1  # grep's first word is the pattern, without -e
        if len(files) < needed:
            return f"{command} needs a file to read (it would wait for the keyboard for ever)"
    return None


# ---------------------------------------------------------------------------
# The desktop, as VM.Desktop serves it
# ---------------------------------------------------------------------------

NAME_WORD = re.compile(r"[a-z0-9 -]{1,24}")


def effect(change: dict, after) -> str | None:
    """What a click did, as a word for a nameless icon (vocab "did"): the window closed, a title came up, a menu
    opened, a toggle flipped; None when nothing that plain happened."""
    summary = change.get("summary") or ""
    if change.get("nothing"):
        return None
    # 12-13 (field test): the grammar of change.compare: 'new window "T": ...', 'window now "T"', 'window "T" in
    # front', 'window "T" gone', 'new menu "File": ...'
    if re.search(r'window "[^"]*" gone', summary) and "new window" not in summary:
        return "close"
    title = (re.search(r'new window "([^"]+)"', summary) or re.search(r'window now "([^"]+)"', summary)
             or re.search(r'window "([^"]+)" in front', summary))
    if title:   # 12-14 (field test, vocabulary): screen text made a plain name, cut at a whole word
        return name_from(title.group(1), prefix="opens")
    if summary.startswith("new menu"):
        return "menu"
    if re.search(r"now (on|off)", summary):
        return "toggle"
    return None


class Refused(Exception):
    """A request the component rejects (bad parameters, a rule): not the model's to fix by another try."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def check_path(path) -> str:
    if not isinstance(path, str) or not DESK_PATH.fullmatch(path):
        raise Refused("INVALID_PARAMS", "a file must be desk/<letters, digits, - _>.txt")
    return path


class Desk:
    """What the desktop holds in one boot, and the actions on it. The component resets it when the VM boots."""

    open_polls = 10       # GTK starts cold on a fresh G16 boot: up to ~15 s for a window
    open_wait = 1.5
    act_wait = 0.7
    settle_polls = 4      # ~3 s more for a dialog or a saved title
    settle_wait = 0.6

    def __init__(self, reader: Reader | None = None, sleep: Callable[[float], None] = time.sleep, eyes=None,
                 clock: Callable[[], float] = time.monotonic, arcade: bool = False):
        self.arcade = arcade   # M55: the games may be opened (the image has them and the new agent)
        self.reader = reader or read_screen
        self.sleep = sleep
        # M40: the eyes (perception/eyes), attached by the daemon; None is M39 exactly
        self.eyes = eyes
        self.clock = clock
        self.eyes_fails = 0
        self.eyes_rest_until = 0.0
        self._scene_ids = itertools.count(1)   # never reused in a run
        self.reset(None)

    def reset(self, boots) -> None:
        self.boots = boots
        self.app: str | None = None   # the app last opened
        self.opened: set[str] = set()  # every app opened in this boot
        self.xterm = False            # sticky: a terminal was opened in this boot
        self.pending = ""             # the terminal line typed since its last Enter
        self.last: dict | None = None  # the last screen handed back
        self.ring: list[tuple] = []   # M40: (scene id, Scene, png) of the last RING screens
        self.last_png: bytes | None = None
        self.last_scene = None
        self.blinkers = Blinkers(self.clock)
        self.titles: set[str] = set()   # 12-14 (review): the window titles in front so far (squashed), for compare

    def needs_fresh(self, app: str, programs_ran: bool) -> bool:
        """Must the desktop be fresh for ``app``? A terminal only where nothing else ran in this boot; nothing
        after a terminal."""
        if self.xterm:
            return True
        return app == "xterm" and (bool(self.opened) or programs_ran)

    # --- looking ---

    def look(self, vm) -> tuple[dict, list]:
        raw = vm.call("display.capture")
        return self._see(raw, base64.b64decode(raw["png"]))

    def _read_lines(self, raw: dict, png: bytes) -> list:
        try:
            return self.reader(png, int(raw["width"]), int(raw["height"]))
        except VMError:
            raise
        except Exception as exc:  # noqa: BLE001 - the OCR helper (a Swift process) failed
            raise VMError("OCR_FAILED", f"could not read the screen: {exc}") from exc

    # --- the eyes (M40) ---

    def eyes_on(self) -> bool:
        """Are the eyes to be used now: attached, built, and not resting after failures."""
        return self.eyes is not None and self.clock() >= self.eyes_rest_until and self.eyes.ready()

    def _eyes_failed(self, exc: Exception) -> None:
        self.eyes_fails += 1
        log.warning("the eyes failed (%d in a row): %s", self.eyes_fails, exc)
        if self.eyes_fails >= EYES_FAILS:
            self.eyes_fails = 0
            self.eyes_rest_until = self.clock() + EYES_REST

    def eyes_status(self) -> dict:
        stats = self.eyes.stats() if self.eyes is not None else {}
        return {"on": self.eyes_on(), "cooling": self.eyes is not None and self.clock() < self.eyes_rest_until,
                "known": stats.get("known", 0), "named_today": stats.get("named_today", 0)}

    def _see(self, raw: dict, png: bytes, prev: bytes | None = None) -> tuple[dict, list]:
        """A capture as the screen handed back: with the eyes, M39's lines plus the numbered things; when the
        eyes fail, the reader's lines alone (never OCR_FAILED for the eyes' sake)."""
        scene = None
        if self.eyes_on():
            try:
                lines, scene, _ = self.eyes.see(png, int(raw["width"]), int(raw["height"]),
                                                str(raw.get("focus") or ""), prev)
                self.eyes_fails = 0
            except Exception as exc:  # noqa: BLE001 - any failure of the eyes falls back to the reader
                self._eyes_failed(exc)
                scene = None
        if scene is None:
            lines = self._read_lines(raw, png)
        shown = screen(raw, lines)
        if raw.get("focus"):
            self.titles = (self.titles | {eyes_change.squash(str(raw["focus"]))}) if len(self.titles) < 200 \
                else self.titles
        if self.eyes is not None:
            if scene is not None:
                number = next(self._scene_ids)
                scene.id = number
                shown["scene"] = number
                shown["elements"] = [{"id": e.id, "kind": e.kind, "text": e.text, "state": list(e.state),
                                      "name": e.name} for e in scene.numbered()[:MAX_ELEMENTS]]
                shown["view"] = self.eyes.view(scene)
                # 12-13 (field test): the view's header already names the window in front, so the prompt's
                # "Window title" line would say it twice
                shown["titled"] = any(e.kind == "window" and "focused" in e.state and not e.extra.get("behind")
                                      for e in scene.elements)
                if scene.grid is not None:   # 12-13 (review): a board's cells can be clicked by name (r4c4)
                    shown["grid"] = f"{scene.grid.cols}x{scene.grid.rows}"
                # 12-14 (field test): the view places things on a map, or by column in a map of characters
                if any((e.kind == "object" and e.at.startswith("x")) or "marks" in (e.extra.get("grid") or {})
                       for e in scene.numbered()):
                    shown["places"] = True
                self.ring = (self.ring + [(number, scene, png)])[-RING:]
            shown["eyes_off"] = scene is None
        self.last, self.last_png, self.last_scene = shown, png, scene
        return shown, lines

    def _from_ring(self, number) -> tuple | None:
        return next((entry for entry in self.ring if entry[0] == number), None)

    def _changed(self, before: dict | None, now: dict) -> bool:
        if before is None:
            return True
        texts = lambda s: [l["text"] for l in s["lines"]]  # noqa: E731 - never the frame: a blinking cursor moves it
        return before["focus"] != now["focus"] or texts(before) != texts(now)

    def settle(self, vm, before: dict | None, wait_for_change: bool) -> dict:
        return self.settle_change(vm, before, wait_for_change)[0]

    def settle_change(self, vm, before: dict | None, wait_for_change: bool, typed: str | None = None):
        """The screen after an action, and (with the eyes) what changed. M40: the eyes compare pixels first
        (the cheap ``diff``), poll while nothing changed, then read the last frame once. ``typed``: a TYPE's text,
        so the change says which field it went into (12-14, live trial)."""
        before_png, before_scene = self.last_png, self.last_scene
        if self.eyes_on() and before_png is not None and before_scene is not None:
            try:
                return self._settle_eyes(vm, before, before_png, before_scene, wait_for_change, typed)
            except VMError:
                raise   # 12-13 (review): the guest's (or the reader's) failure, not the eyes': on_request's, as in M39
            except Exception as exc:  # noqa: BLE001 - the M39 way below
                self._eyes_failed(exc)
        self.sleep(self.act_wait)
        now, _ = self.look(vm)
        for _ in range(self.settle_polls if wait_for_change else 0):
            if self._changed(before, now):
                break
            self.sleep(self.settle_wait)
            now, _ = self.look(vm)
        return now, None

    def _poll(self, vm, before_png: bytes) -> tuple[dict, bytes, dict]:
        raw = vm.call("display.capture")
        png = base64.b64decode(raw["png"])
        return raw, png, self.eyes.diff(before_png, png)

    def _settle_eyes(self, vm, before, before_png: bytes, before_scene, wait_for_change: bool,
                     typed: str | None = None):
        """Poll the cheap diff while nothing changed. 12-13 (review): a change made only of small boxes (at most
        24x24) is polled once more before it counts: if it changed back, with the window the same, it blinks (a
        cursor, a spinner) and is learned, not reported, and the wait goes on; one that held over two polls is a
        change. (Stopping at the first non-empty diff, as before, never let a blinker be learned.)"""
        focus0 = (before or {}).get("focus", "")
        known = set(self.titles)   # the titles in front before this action: a new one is not "back in view"
        self.sleep(self.act_wait)
        raw, png, d = self._poll(vm, before_png)
        self.blinkers.seen_focus(str(raw.get("focus") or ""))
        kept, prev = filter_diff(d, self.blinkers.current()), []
        for _ in range(self.settle_polls if wait_for_change else 0):
            if str(raw.get("focus") or "") != focus0 or crowded(d):
                break
            if kept and (prev or any(b[2] > BLINKER_SIDE or b[3] > BLINKER_SIDE for b in kept)):
                break   # a big change, or a small one that held
            self.sleep(self.settle_wait)
            raw, png, d = self._poll(vm, before_png)
            if kept:   # small, seen once: did it change back?
                self.blinkers.learn(kept, filter_diff(d), str(raw.get("focus") or "") == focus0)
            prev, kept = kept, filter_diff(d, self.blinkers.current())
        now, _ = self._see(raw, png, prev=before_png)
        if self.last_scene is None:   # the eyes failed on the full read: lines only, no change
            return now, None
        diff = self.last_scene.diff
        boxes = filter_diff(diff, self.blinkers.current())
        change = compare(before_scene, self.last_scene, boxes, diff, note=crowded(diff), known=known, typed=typed)
        return now, change

    # --- acting ---

    def serve(self, vm, action: str, params: dict) -> dict:
        handler = getattr(self, f"_{action}", None)
        if action not in ACTIONS or handler is None:
            raise Refused("INVALID_PARAMS", f"unknown action {action!r}; one of {', '.join(ACTIONS)}")
        result = handler(vm, params)
        if self.eyes is not None and isinstance(result, dict):
            result["eyes"] = self.eyes_status()   # M40: the drive keeps it for the outlook (12-13)
        return result

    def _acted(self, vm, before: dict | None, wait: bool, typed: str | None = None) -> dict:
        now, change = self.settle_change(vm, before, wait, typed)
        out = {"screen": now}
        if change is not None:
            out["change"] = change.as_dict()
        return out

    def apps(self) -> tuple[str, ...]:
        return APPS + GAMES if self.arcade else APPS

    def _open(self, vm, params) -> dict:
        app = params.get("app")
        if app not in self.apps():
            raise Refused("INVALID_PARAMS", f"app must be one of {', '.join(self.apps())}")
        if app in GAMES:
            return self._open_game(vm, app)
        file = params.get("file")
        if file is not None and app != "mousepad":
            raise Refused("INVALID_PARAMS", "only mousepad opens a file")
        seed = params.get("seed") or {}
        if not isinstance(seed, dict) or len(seed) > MAX_SEEDS:
            raise Refused("INVALID_PARAMS", f"at most {MAX_SEEDS} seed files")
        for path, text in seed.items():
            check_path(path)
            if not isinstance(text, str) or len(text) > MAX_SEED_CHARS:
                raise Refused("INVALID_PARAMS", f"a seed file is text of at most {MAX_SEED_CHARS} characters")
        if file is not None:
            check_path(file)
        vm.call("fs.mkdir", path="desk")
        files = dict(seed)
        if file is not None and file not in files:
            files[file] = ""  # opened on a file that exists, Ctrl+S saves in place with no dialog
        for path, text in files.items():
            vm.call("fs.write", path=path, data=base64.b64encode(text.encode()).decode("ascii"))
        vm.call("app.launch", app=app, **({"file": file} if file else {}))
        self.opened.add(app)
        self.app = app
        if app == "xterm":
            self.xterm, self.pending = True, ""
        want = file.rsplit("/", 1)[-1].casefold() if file else None
        if self.eyes is not None:
            self.eyes.new_session()
        shown = None
        for poll in range(self.open_polls):
            if poll:
                self.sleep(self.open_wait)
            shown, _ = self.look(vm)
            # 12-13 (live on the G16): xterm is titled before bash draws its prompt, so the first screen read
            # empty and the model saw "no text"; a terminal counts as open once something is on it
            if self._is_open(app, want, shown["focus"]) and (app != "xterm" or shown["lines"]):
                # M40: her sight names an icon only here, when the drive says she is alone (names: 1); never in
                # close, which runs as the user arrives (12-13)
                if params.get("names") == 1 and self.eyes is not None and self.eyes_on():
                    try:
                        self.eyes.flush_names(limit=1)
                    except Exception as exc:  # noqa: BLE001 - naming is a nicety
                        log.info("naming failed: %s", exc)
                return {"screen": shown}
        return {"screen": shown, "error": "NOT_OPEN",
                "message": f"{app} did not come to the front (the window is {shown['focus'] if shown else ''!r})"}

    def _open_game(self, vm, app: str) -> dict:
        """M55: the game starts in the guest (its argv is the agent's); open once it runs and has a window in
        front. Up to ~30 s: llvmpipe and a cold disk make the first frame slow."""
        vm.call("game.start", name=app)
        self.opened.add(app)
        self.app = app
        if self.eyes is not None:
            self.eyes.new_session()
        shown = None
        for poll in range(self.open_polls * 2):
            self.sleep(self.open_wait)
            status = vm.call("game.status")
            if status.get("game") != app:
                return {"screen": shown, "error": "NOT_OPEN",
                        "message": f"{app} exited at the start (code {status.get('exited')})"}
            shown, _ = self.look(vm)
            if shown.get("focus") and poll >= 1:
                return {"screen": shown}
        return {"screen": shown, "error": "NOT_OPEN", "message": f"{app} showed no window"}

    def _run(self, vm, params) -> dict:
        """M55: her controller plays the game in front for a few seconds, on its own (agent ``arcade.run``).
        The program is built here around her code (``arcade.program``) and written to arcade/<game>.py."""
        from . import arcade
        if self.app not in GAMES:
            raise Refused("INVALID_PARAMS", "run is for a game: open one first")
        code = params.get("code")
        if not isinstance(code, str) or not code.strip() or len(code) > arcade.MAX_CODE or "def act" not in code:
            raise Refused("INVALID_PARAMS", f"code is a controller defining act(frame, memory), at most "
                                            f"{arcade.MAX_CODE} characters")
        seconds = params.get("seconds") or RUN_SECONDS
        if not isinstance(seconds, int) or not 1 <= seconds <= RUN_SECONDS:
            raise Refused("INVALID_PARAMS", f"seconds is 1 to {RUN_SECONDS}")
        path = f"arcade/{self.app}.py"
        vm.call("fs.mkdir", path="arcade")
        vm.call("fs.write", path=path, data=base64.b64encode(arcade.program(code).encode()).decode("ascii"))
        before = self.last
        ran = vm.call("arcade.run", path=path, seconds=seconds, fps=RUN_FPS)
        out = self._acted(vm, before, False)
        out["run"] = ran
        return out

    @staticmethod
    def _is_open(app: str, want: str | None, focus: str) -> bool:
        """Mousepad by its file's name in the title (a leftover window, or the file opened as a tab of one, is
        told apart); xterm by its name, or the user@host: folder title Debian's bash gives it."""
        focus = focus.casefold()
        if app == "mousepad":
            return want is not None and want in focus or want is None and "mousepad" in focus
        return "xterm" in focus or re.search(r"\w@[\w.-]+:", focus) is not None

    def _look(self, vm, params) -> dict:
        return {"screen": self.look(vm)[0]}

    def _key(self, vm, params) -> dict:
        key = params.get("key")
        keys = DESK_KEYS + (GAME_KEYS if self.app in GAMES else ())
        if not isinstance(key, str) or not (key in keys or len(key) == 1 and printable(key) and key != "\n"):
            raise Refused("INVALID_PARAMS", f"a key is one of {', '.join(keys)} or one character")
        if self.xterm:
            refused = self._terminal_key(key)
            if refused:
                return {"screen": self.last, "error": "NOT_ALLOWED", "message": refused}
        before = self.last
        vm.call("hid.key", key=key)
        if self.xterm:
            self.pending = "" if key == "Enter" else self.pending[:-1] if key == "Backspace" else self.pending + key
        return self._acted(vm, before, key in SETTLE_KEYS)

    def _terminal_key(self, key: str) -> str | None:
        if key in ("Tab", "Escape") or key.startswith("Ctrl+"):
            return f"{key} is not used in the terminal: type the command and press Enter"
        if key == "Enter":
            return shell_problem(self.pending)
        if key == "Backspace":
            return None
        return shell_partial_problem(self.pending + key)

    def _type(self, vm, params) -> dict:
        text = params.get("text")
        if not isinstance(text, str) or not text or len(text) > MAX_TYPE or not printable(text):
            raise Refused("INVALID_PARAMS", f"text is 1 to {MAX_TYPE} plain ASCII characters (\\n for Enter)")
        if self.xterm:
            *whole, rest = (self.pending + text).split("\n")
            for line in whole:
                problem = shell_problem(line)
                if problem:
                    return {"screen": self.last, "error": "NOT_ALLOWED", "message": problem}
            problem = shell_partial_problem(rest)
            if problem:
                return {"screen": self.last, "error": "NOT_ALLOWED", "message": problem}
        before = self.last
        # 12-13 (end to end on the G16): xdotool's typed newline reaches xterm but Mousepad (GTK) drops it, so
        # "a\nb" became "ab" in the file; each newline is an Enter key instead
        parts = text.split("\n")
        for i, part in enumerate(parts):
            if part:
                vm.call("hid.type", text=part)
            if i < len(parts) - 1:
                vm.call("hid.key", key="Enter")
        if self.xterm:
            self.pending = (self.pending + text).split("\n")[-1]
        return self._acted(vm, before, "\n" in text, typed=text)

    def _fresh_lines(self, vm) -> tuple[dict, list]:
        """The screen to find a text click's place on. 12-13 (review): with the eyes, one capture and the cheap diff
        against the screen kept last; when nothing changed (in the same window) that screen's lines stand, and the
        full read (~0.35 s) is saved, as a CLICK #n's is. Without them, M39's look."""
        if not (self.eyes_on() and self.last_png is not None and self.last_scene is not None and self.last):
            return self.look(vm)
        raw = vm.call("display.capture")
        now_png = base64.b64decode(raw["png"])
        try:
            d = self.eyes.diff(self.last_png, now_png)
            same = (not filter_diff(d, self.blinkers.current()) and not crowded(d)
                    and str(raw.get("focus") or "") == self.last.get("focus"))
        except Exception as exc:  # noqa: BLE001 - then the full read decides
            self._eyes_failed(exc)
            same = False
        if same:
            self.last_png = now_png
            return self.last, self.last_scene.lines
        return self._see(raw, now_png)

    def _click(self, vm, params) -> dict:
        text, element, cell = params.get("text"), params.get("element"), params.get("cell")
        if sum(v is not None for v in (text, element, cell)) != 1:
            raise Refused("INVALID_PARAMS", "click names one of: the text to click, an element (#n), a board's cell")
        if element is not None:
            return self._click_element(vm, element, params.get("scene"))
        if cell is not None:
            return self._click_cell(vm, cell, params.get("scene"))
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_LINE:
            raise Refused("INVALID_PARAMS", "click names the text to click (what the screen shows)")
        shown, lines = self._fresh_lines(vm)
        try:
            x, y = find_text(lines, text, int(params.get("occurrence") or 1))
        except VMError as exc:
            return {"screen": shown, "error": exc.code, "message": str(exc)}
        if self.last_scene is not None:   # M40: on the word's own box, not an estimate within the line
            word = next((b for t, b in self.last_scene.words if holds(b, (x, y), 1)), None)
            if word is not None:
                x = round(centre(word)[0])
        vm.call("hid.click", x=x, y=y)
        return self._acted(vm, shown, True)

    @staticmethod
    def _element_params(element, number) -> tuple[int, int]:
        if not isinstance(element, int) or isinstance(element, bool) or not 1 <= element <= MAX_ELEMENTS:
            raise Refused("INVALID_PARAMS", f"element is a number from 1 to {MAX_ELEMENTS}")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise Refused("INVALID_PARAMS", "an element is named with the screen (scene) it was shown on")
        return element, number

    def _element(self, element, number):
        """(Scene, png, Element) or an error value: the screen must still be kept and have that number."""
        element, number = self._element_params(element, number)
        entry = self._from_ring(number)
        if entry is None:
            return {"screen": self.last, "error": "NOT_ON_SCREEN", "message": "that screen is gone; look again"}
        _, scene, png = entry
        el = scene.find(element)
        if el is None:
            return {"screen": self.last, "error": "NOT_ON_SCREEN", "message": f"there is no #{element} on that screen"}
        return scene, png, el

    def _rematch(self, el, scene, now_scene):
        """Where the thing is on a fresh scene, or why it cannot be clicked. Strict: same kind and the same
        (non-empty) text, or with no text the same picture within 24 px; two candidates are no answer; and a
        point under a menu or dialog that has opened since is not clicked (12-13: CLICK #9 of the old screen
        would land on the File menu's items)."""
        # 12-13 (field test): what lies behind a dialog in front has no number; found there, it is refused as such
        pool = [e for e in now_scene.elements if e.id > 0 or e.extra.get("behind")]
        if el.text.strip():
            found = [e for e in pool if e.kind == el.kind and squash(e.text) == squash(el.text)
                     and abs(centre(e.box)[1] - centre(el.box)[1]) <= max(40, el.box[3])]
        else:
            found = [e for e in pool if e.kind == el.kind and e.dh and el.dh
                     and hamming(e.dh, el.dh) <= 6
                     and max(abs(a - b) for a, b in zip(centre(e.box), centre(el.box))) <= REMATCH_RADIUS]
        if len(found) != 1:
            return None, (f"#{el.id} is no longer on screen" if not found
                          else f"#{el.id} cannot be told apart from others now; look again")
        if found[0].extra.get("behind"):
            return None, "behind a dialog; answer the dialog first"
        point = found[0].click
        top = now_scene.top
        if top is not None and holds(top, point) and not (scene.top is not None and meet(scene.top, top)):
            return None, "covered by a menu/dialog; look again"
        return point, None

    def _click_element(self, vm, element, number) -> dict:
        found = self._element(element, number)
        if isinstance(found, dict):
            return found
        scene, png, el = found
        if not self.eyes_on():
            return {"screen": self.last, "error": "NOT_ON_SCREEN", "message": "the numbered view is off; look again"}
        raw = vm.call("display.capture")
        now_png = base64.b64decode(raw["png"])
        shown = self.last
        if self._unchanged_at(png, now_png, el.box):
            # nothing changed where it is: its point stands, no read needed (saves ~0.4 s). 12-13 (review): only
            # the point comes from the old screen; the newest one stays the "before" of the report (an action
            # earlier in the reply changed the screen since, and its change is not this click's)
            point = el.click
            self.last_png = now_png
            if self.last_scene is None:   # the eyes failed on the last read: the old scene is the best there is
                self.last_scene = scene
        else:
            shown, _ = self._see(raw, now_png)
            if self.last_scene is None:
                return {"screen": shown, "error": "NOT_ON_SCREEN", "message": "the numbered view is off; look again"}
            point, why = self._rematch(el, scene, self.last_scene)
            if point is None:
                return {"screen": shown, "error": "NOT_ON_SCREEN", "message": why}
        vm.call("hid.click", x=int(point[0]), y=int(point[1]))
        out = self._acted(vm, shown, True)
        if self.eyes is not None and "change" in out:
            self.eyes.learn_effect(el, effect(out["change"], self.last_scene), png)
        return out

    def _unchanged_at(self, png: bytes, now_png: bytes, where) -> bool:
        """Did nothing change over ``where`` between a kept frame and a fresh one? 12-13 (review): a resized frame,
        the helper's 64-box cap or a change over a quarter of the frame is "everything", and the raw boxes count
        (only slivers and learned blinkers dropped, not caret-sized ones: a small solid piece that moved is a
        change here, and a false alarm costs one read)."""
        try:
            d = self.eyes.diff(png, now_png)
        except Exception as exc:  # noqa: BLE001 - then the full read decides
            self._eyes_failed(exc)
            return False
        if crowded(d) or float(d.get("frac") or 0) > WHOLE:
            return False
        blinkers = self.blinkers.current()
        boxes = [tuple(b[:4]) for b in diff_boxes(d)
                 if b[2] > 3 and b[3] > 3 and not any(meet(tuple(b[:4]), k) for k in blinkers)]
        return not any(meet(where, b) or holds(b, centre(where)) for b in boxes)

    def _click_cell(self, vm, cell, number) -> dict:
        """12-13 (review): a board's cell by name (``CLICK r4c4``): an empty square a piece moves to is no numbered
        thing. The point is the cell's centre on the grid of the screen she was shown, checked against a fresh
        capture as an element's is; she still never gives a pixel."""
        if not isinstance(cell, str) or not CELL.fullmatch(cell.strip().lower()):
            raise Refused("INVALID_PARAMS", "a cell is r<row>c<column>, as the view names it (r4c4)")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise Refused("INVALID_PARAMS", "a cell is named with the screen (scene) it was shown on")
        row, col = (int(v) for v in CELL.fullmatch(cell.strip().lower()).groups())
        entry = self._from_ring(number)
        if entry is None:
            return {"screen": self.last, "error": "NOT_ON_SCREEN", "message": "that screen is gone; look again"}
        _, scene, png = entry
        grid = scene.grid
        if grid is None:
            return {"screen": self.last, "error": "NOT_ON_SCREEN", "message": "there is no board on that screen"}
        if not (1 <= row <= grid.rows and 1 <= col <= grid.cols):
            return {"screen": self.last, "error": "NOT_ON_SCREEN",
                    "message": f"there is no r{row}c{col} on that board (r1c1 to r{grid.rows}c{grid.cols})"}
        if not self.eyes_on():
            return {"screen": self.last, "error": "NOT_ON_SCREEN", "message": "the numbered view is off; look again"}
        raw = vm.call("display.capture")
        now_png = base64.b64decode(raw["png"])
        shown = self.last
        if self._unchanged_at(png, now_png, grid.box):
            self.last_png = now_png
            if self.last_scene is None:
                self.last_scene = scene
            point = grid.centre(row, col)
        else:   # the board changed (a move): its lattice is read again
            shown, _ = self._see(raw, now_png)
            now = self.last_scene
            if now is None:
                return {"screen": shown, "error": "NOT_ON_SCREEN", "message": "the numbered view is off; look again"}
            if now.grid is None or (now.grid.cols, now.grid.rows) != (grid.cols, grid.rows):
                return {"screen": shown, "error": "NOT_ON_SCREEN",
                        "message": "the board is no longer on screen; look again"}
            point = now.grid.centre(row, col)
            if (now.top is not None and holds(now.top, point)
                    and not (scene.top is not None and meet(scene.top, now.top))):
                return {"screen": shown, "error": "NOT_ON_SCREEN", "message": "covered by a menu/dialog; look again"}
        vm.call("hid.click", x=int(point[0]), y=int(point[1]))
        return self._acted(vm, shown, True)

    def _name(self, vm, params) -> dict:
        """M40: her own word for an icon or an object (NAME #n word). No guest op."""
        word = params.get("text")
        if not isinstance(word, str) or not NAME_WORD.fullmatch(" ".join(word.lower().split())):
            raise Refused("INVALID_PARAMS", "a name is 1 to 24 of a-z, 0-9, space and -")
        found = self._element(params.get("element"), params.get("scene"))
        if isinstance(found, dict):
            return found
        _, png, el = found
        if not el.dh or self.eyes is None:
            return {"screen": self.last, "error": "NOT_AN_ICON",
                    "message": f"#{el.id} has no picture to name (it is {el.kind} {el.text!r})"}
        word = " ".join(word.lower().split())
        if not self.eyes.name(el, word, png):
            return {"screen": self.last, "error": "NOT_AN_ICON", "message": f"#{el.id} could not be named"}
        return {"screen": self.last, "named": word}

    def _read(self, vm, params) -> dict:
        path = check_path(params.get("path"))
        try:
            data = vm.call("fs.read", path=path)["data"]
        except VMError as exc:
            if exc.code == "NOT_FOUND" or "FileNotFoundError" in str(exc):
                return {"text": None}
            raise
        return {"text": base64.b64decode(data).decode("utf-8", "replace")}

    def _close(self, vm, params) -> dict:
        """Best effort, errors swallowed: Escape first (it closes a file chooser, where Ctrl+Q does nothing),
        then quit, discarding what was not saved. A terminal is left with exit, unless a line is half typed."""
        try:
            if self.app in GAMES:
                vm.call("game.stop")
            elif self.app == "xterm":
                if not self.pending:
                    vm.call("hid.type", text="exit\n")
            elif self.app == "mousepad":
                vm.call("hid.key", key="Escape")
                vm.call("hid.key", key="Ctrl+Q")
                self.sleep(self.act_wait)
                _, lines = self.look(vm)
                for label in DISCARD:
                    try:
                        x, y = find_text(lines, label)
                    except VMError:
                        continue
                    vm.call("hid.click", x=x, y=y)
                    break
        except Exception:  # noqa: BLE001 - closing is tidying; the next boot is fresh anyway
            pass
        if self.eyes is not None:
            try:
                self.eyes.vocab.save(force=True)   # the counts; never naming here (12-13)
            except Exception as exc:  # noqa: BLE001
                log.info("could not keep the eyes' words: %s", exc)
        self.app = None
        return {}
