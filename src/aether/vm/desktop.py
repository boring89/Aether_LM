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
import re
import shlex
import time
from typing import Callable

from .machine import VMError

APPS = ("mousepad", "xterm")
ACTIONS = ("open", "look", "key", "type", "click", "read", "close")
# the deployed agent's keys (agent.py KEYS), or one character; nothing else reaches the guest
DESK_KEYS = ("Enter", "Backspace", "Ctrl+S", "Ctrl+N", "Ctrl+A", "Ctrl+Q", "Escape", "Tab")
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
# keys after which the screen is expected to change (a dialog, a new document, a saved title): wait for it
SETTLE_KEYS = ("Enter", "Ctrl+S", "Ctrl+N", "Ctrl+Q")
DISCARD = ("Don't Save", "Close without Saving", "Discard")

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

    def __init__(self, reader: Reader | None = None, sleep: Callable[[float], None] = time.sleep):
        self.reader = reader or read_screen
        self.sleep = sleep
        self.reset(None)

    def reset(self, boots) -> None:
        self.boots = boots
        self.app: str | None = None   # the app last opened
        self.opened: set[str] = set()  # every app opened in this boot
        self.xterm = False            # sticky: a terminal was opened in this boot
        self.pending = ""             # the terminal line typed since its last Enter
        self.last: dict | None = None  # the last screen handed back

    def needs_fresh(self, app: str, programs_ran: bool) -> bool:
        """Must the desktop be fresh for ``app``? A terminal only where nothing else ran in this boot; nothing
        after a terminal."""
        if self.xterm:
            return True
        return app == "xterm" and (bool(self.opened) or programs_ran)

    # --- looking ---

    def look(self, vm) -> tuple[dict, list]:
        raw = vm.call("display.capture")
        try:
            lines = self.reader(base64.b64decode(raw["png"]), int(raw["width"]), int(raw["height"]))
        except VMError:
            raise
        except Exception as exc:  # noqa: BLE001 - the OCR helper (a Swift process) failed
            raise VMError("OCR_FAILED", f"could not read the screen: {exc}") from exc
        self.last = screen(raw, lines)
        return self.last, lines

    def _changed(self, before: dict | None, now: dict) -> bool:
        if before is None:
            return True
        texts = lambda s: [l["text"] for l in s["lines"]]  # noqa: E731 - never the frame: a blinking cursor moves it
        return before["focus"] != now["focus"] or texts(before) != texts(now)

    def settle(self, vm, before: dict | None, wait_for_change: bool) -> dict:
        self.sleep(self.act_wait)
        now, _ = self.look(vm)
        for _ in range(self.settle_polls if wait_for_change else 0):
            if self._changed(before, now):
                break
            self.sleep(self.settle_wait)
            now, _ = self.look(vm)
        return now

    # --- acting ---

    def serve(self, vm, action: str, params: dict) -> dict:
        handler = getattr(self, f"_{action}", None)
        if action not in ACTIONS or handler is None:
            raise Refused("INVALID_PARAMS", f"unknown action {action!r}; one of {', '.join(ACTIONS)}")
        return handler(vm, params)

    def _open(self, vm, params) -> dict:
        app = params.get("app")
        if app not in APPS:
            raise Refused("INVALID_PARAMS", f"app must be one of {', '.join(APPS)}")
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
        shown = None
        for poll in range(self.open_polls):
            if poll:
                self.sleep(self.open_wait)
            shown, _ = self.look(vm)
            # 12-13 (live on the G16): xterm is titled before bash draws its prompt, so the first screen read
            # empty and the model saw "no text"; a terminal counts as open once something is on it
            if self._is_open(app, want, shown["focus"]) and (app != "xterm" or shown["lines"]):
                return {"screen": shown}
        return {"screen": shown, "error": "NOT_OPEN",
                "message": f"{app} did not come to the front (the window is {shown['focus'] if shown else ''!r})"}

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
        if not isinstance(key, str) or not (key in DESK_KEYS or len(key) == 1 and printable(key) and key != "\n"):
            raise Refused("INVALID_PARAMS", f"a key is one of {', '.join(DESK_KEYS)} or one character")
        if self.xterm:
            refused = self._terminal_key(key)
            if refused:
                return {"screen": self.last, "error": "NOT_ALLOWED", "message": refused}
        before = self.last
        vm.call("hid.key", key=key)
        if self.xterm:
            self.pending = "" if key == "Enter" else self.pending[:-1] if key == "Backspace" else self.pending + key
        return {"screen": self.settle(vm, before, key in SETTLE_KEYS)}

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
        return {"screen": self.settle(vm, before, "\n" in text)}

    def _click(self, vm, params) -> dict:
        text = params.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_LINE:
            raise Refused("INVALID_PARAMS", "click names the text to click (what the screen shows)")
        shown, lines = self.look(vm)
        try:
            x, y = find_text(lines, text, int(params.get("occurrence") or 1))
        except VMError as exc:
            return {"screen": shown, "error": exc.code, "message": str(exc)}
        vm.call("hid.click", x=x, y=y)
        return {"screen": self.settle(vm, shown, True)}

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
            if self.app == "xterm":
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
        self.app = None
        return {}
