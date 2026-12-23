"""Using the computer (M39, 12-13): Aether operates its workshop VM's desktop like a person, in small tasks a
program can check.

The user agreed on the principles on 12-13:

- **Keyboard first.** It types and presses keys; when it must click, it names text it sees on the screen and
  ``VM.Desktop`` finds where OCR read it. The model never gives coordinates (the capability has none).
- **Small tasks with a checkable result** (``make_task``): a file's content, read back through the guest's file
  ops after every batch of actions, so a task that is done ends the session at once, DONE or not.
- **A ladder**, as the puzzles have: two successes in a row take it a level up, two failures a level down
  (levels 1..5), so a hard task it keeps failing does not sink its competence for long.
- **Cheap.** One text-only model call per step, at most ``desktop_steps`` (12) a session, and the screen goes
  to the model as numbered OCR lines, never as an image. A session is at most ~50 VM requests.
- **Paced** in the "steady" group with play and making (``desktop_every``), and behind ``AETHER_DESKTOP``: on only
  in the daemon (``desktop_on``), like the lanes, so the tests of everything else are unaffected.

A session that could not be held (the VM did not come up, the desktop was reset, the user came back) records no
outcome and comes back sooner, as play's do.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..perception.eyes.change import quote
from ..vm.desktop import DESK_KEYS, MAX_TYPE, printable, squash
from .making import VM_BOOT_WAIT

DESK_PROMPT = """你正在用一台電腦: you are Aether, using the small Linux desktop in your VM like a person at a
keyboard. You see the screen as the text read off it (by OCR, so it may be a little wrong), line by line, numbered.

You act with these commands, one per line, at most 3 in a reply:
KEY <key>         one of Enter, Backspace, Tab, Escape, Ctrl+A, Ctrl+N, Ctrl+Q, Ctrl+S, or one character
TYPE <text>       types the text (plain ASCII; write \\n where Enter should be pressed)
CLICK "<text>"    clicks text you can see on the screen; CLICK "<text>" 2 clicks the second place it is shown
CLICK #<n>        clicks screen line n
DONE              the task is done (it will be checked)
GIVE UP           you cannot do it

Keyboard first: type and use keys, and click only on text you can see. In Mousepad, Ctrl+A selects all the text,
typing replaces what is selected, Ctrl+S saves. In a terminal, type a whole command with \\n at its end.
Reply with one line THINK: <a few words>, then your commands, written in capitals as above and with no colon.
For example:
THINK: select all, type the total, save
KEY Ctrl+A
TYPE 279
KEY Ctrl+S"""

# M40 (12-13): put before "For example:" when the screen comes numbered (the constant above stays as it is,
# so a reader of M39's prompt, and its example, are unchanged)
EYES_NOTE = """With the eyes on, the screen is a numbered list of things (windows, menus, buttons, fields, icons, text):
CLICK #<n>        clicks thing n of the numbered list (not a line)
NAME #<n> <word>  remembers your own word for icon or object n (1-3 plain words), so next time it shows by name
"disabled" means it cannot be used now; "icon ?" means not named yet (the words after it say how it is drawn,
e.g. "icon ? x-mark"); icon "close" is your word for it, "close"? a guess. "opens a menu" is a menu bar word; a
slider or a bar says its level; a scrollbar says what is out of view, and clicking it shows more.
TYPE goes where the list says "typing goes here": the focused field, or the text area at its caret. In a dialog,
type into its focused field and press Enter; click only what typing and keys cannot do, since a click elsewhere
moves the focus, and your typing, away from that field.
每個結果會說畫面變了什麼；nothing changed 表示動作沒有效果，換個方法。
"""
# 12-14 (live trial): M39's sentences that are untrue of a numbered list, and what the eyes say instead: the 9B,
# told both that #n is "screen line n" and "thing n", wrote CLICK "4" for the dialog's name field
M39_WORDS = (("You see the screen as the text read off it (by OCR, so it may be a little wrong), line by line, "
              "numbered.",
              "You see the screen as a numbered list of the things on it, read off it (by OCR, so a word may be a "
              "little wrong)."),
             ("CLICK #<n>        clicks screen line n\n", ""),
             ("Keyboard first: type and use keys, and click only on text you can see.",
              "Keyboard first: type and use keys, and click only what keys cannot do."))
# 12-13 (review): added to EYES_NOTE only when the screen holds a board (a grid line in the view)
GRID_NOTE = """CLICK r<row>c<col> clicks that cell of the board, an empty one too (r1c1 is the top left)
"""
# 12-14 (field test): added only when the view places things on a map ("x4 y7 of 10") or reads a map drawn in
# characters ("@ col 16")
MAP_NOTE = """On a map, "x4 y7 of 10" is where a thing is (x1 y1 top left, x10 y10 bottom right). In a map drawn in
characters, "row 5" counts lines down and "@ col 16" is the column of @ in its row: same col, same column.
"""

WORDS = ("apple", "river", "stone", "cloud", "tiger", "maple", "bread", "chair", "lemon", "ocean", "piano",
         "robot", "sugar", "train", "wheat", "zebra", "eagle", "flame", "grape", "honey", "ivory", "jelly",
         "koala", "llama", "mango", "noble", "olive", "pearl", "quilt", "raven", "sheep", "tulip", "umbra",
         "vivid", "whale", "yacht", "amber", "badge", "cedar", "daisy", "ember", "frost", "glove", "hazel",
         "igloo", "jewel", "kettle", "lotus", "medal", "nectar", "orbit", "plume", "quartz", "rocket", "saddle",
         "timber", "violin", "walrus", "yogurt", "zipper")

KIND_ZH = {"type-line": "打一行字並存檔", "sum": "把檔裡的數字加總", "sort": "把字照字母排好",
           "save-as": "開新文件並另存成新檔", "terminal": "用終端機數出含某個字的行數"}


def norm(text: str) -> str:
    """A file's text as compared: CRLF as LF, no spaces at line ends, no blank lines at the start or end (an
    editor may add a final newline)."""
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip("\n")


@dataclass
class Task:
    level: int
    kind: str
    app: str
    file: str | None          # what mousepad opens (None: xterm)
    seed: dict = field(default_factory=dict)  # path -> text, put in place before the app opens
    path: str = ""            # the file read back and checked
    goal: str = ""            # for the model (English, ASCII content)
    short: str = ""           # for Aether's own record (Chinese)
    expected: str = ""

    def check(self, text: str | None) -> bool:
        if text is None:
            return False
        got = norm(text)
        if self.kind == "sort":
            return [line.strip() for line in got.split("\n") if line.strip()] == self.expected.split("\n")
        if self.kind in ("sum", "terminal"):
            return got.strip() == self.expected
        return got == self.expected


def _name(rng, word: str | None = None) -> str:
    return f"desk/{word or rng.choice(WORDS)}-{rng.randrange(100, 1000)}.txt"


def make_task(rng, level: int) -> Task:
    """A task of this level, all of it from ``rng``: ASCII words from ``WORDS`` (no word holds another, so a
    count by grep, grep -x or by eye agrees) and numbers of two digits (OCR drops short lone strings)."""
    level = max(1, min(5, int(level)))
    if level == 1:
        file, line = _name(rng), " ".join(rng.sample(WORDS, rng.randint(3, 5)))
        return Task(1, "type-line", "mousepad", file, {file: ""}, file,
                    f"Mousepad is open on the empty file {file}. Type this line into it:\n{line}\n"
                    "then save it with Ctrl+S.", KIND_ZH["type-line"], line)
    if level == 2:
        file, numbers = _name(rng, "numbers"), [rng.randint(10, 99) for _ in range(rng.randint(4, 6))]
        return Task(2, "sum", "mousepad", file, {file: "\n".join(map(str, numbers)) + "\n"}, file,
                    f"Mousepad is open on {file}, which holds {len(numbers)} numbers, one per line. Replace all "
                    "of its text with their total (only that number), then save it with Ctrl+S.",
                    KIND_ZH["sum"], str(sum(numbers)))
    if level == 3:
        file, words = _name(rng, "words"), rng.sample(WORDS, 5)
        while words == sorted(words):
            rng.shuffle(words)
        return Task(3, "sort", "mousepad", file, {file: "\n".join(words) + "\n"}, file,
                    f"Mousepad is open on {file}, which holds 5 words, one per line. Replace its text with the "
                    "same words in alphabetical order, one per line, then save it with Ctrl+S.",
                    KIND_ZH["sort"], "\n".join(sorted(words)))
    if level == 4:
        scratch, path = _name(rng, "scratch"), _name(rng)
        lines = [" ".join(rng.sample(WORDS, 3)) for _ in range(2)]
        return Task(4, "save-as", "mousepad", scratch, {scratch: ""}, path,
                    f"Mousepad is open on the empty file {scratch}. Make a new document with Ctrl+N and type these "
                    f"two lines into it:\n{lines[0]}\n{lines[1]}\nThen save it with Ctrl+S: in the save dialog, "
                    f"type the full name /srv/world/{path} and press Enter.", KIND_ZH["save-as"], "\n".join(lines))
    word = rng.choice(WORDS)
    others = [w for w in WORDS if w != word]
    count = rng.randint(2, 3)
    lines = [word] * count + rng.sample(others, rng.randint(6, 9) - count)
    rng.shuffle(lines)
    file, answer = _name(rng, "list"), _name(rng, "count")
    return Task(5, "terminal", "xterm", None, {file: "\n".join(lines) + "\n"}, answer,
                f"A terminal (bash) is open in the folder /srv/world. The file {file} holds one word per line. "
                f"Using the terminal, write into the file {answer} the number of lines that contain the word "
                f"{word} (only the number), for example with grep -c and >. Only simple file commands work there "
                "(no ; & $ ( ), no paths starting with / or ..).", KIND_ZH["terminal"], str(count))


def climb(state: dict, good: bool) -> None:
    """The ladder, as the puzzles': two in a row up or down, within 1..5."""
    state["streak"] = max(1, state["streak"] + 1) if good else min(-1, state["streak"] - 1)
    if state["streak"] >= 2 and state["level"] < 5:
        state["level"], state["streak"] = state["level"] + 1, 0
    elif state["streak"] <= -2 and state["level"] > 1:
        state["level"], state["streak"] = state["level"] - 1, 0


# --------------------------------------------------------------------------- the action grammar

@dataclass
class Action:
    verb: str            # KEY, TYPE, CLICK, LINE (CLICK #n), CELL (CLICK r4c4), NAME (NAME #n word), DONE, GIVE UP
    arg: str = ""
    n: int = 1

    def describe(self) -> str:
        if self.verb == "TYPE":
            return f"TYPE {self.arg[:60]!r}"
        if self.verb == "CLICK":
            return f'CLICK "{self.arg[:60]}"' + (f" {self.n}" if self.n > 1 else "")
        if self.verb == "LINE":
            return f"CLICK #{self.n}"
        if self.verb == "CELL":
            return f"CLICK {self.arg}"
        if self.verb == "NAME":
            return f"NAME #{self.n} {self.arg}"
        return f"{self.verb} {self.arg}".strip()


KEY_ALIASES = {"enter": "Enter", "return": "Enter", "backspace": "Backspace", "tab": "Tab", "esc": "Escape",
               "escape": "Escape", **{f"ctrl+{c}": f"Ctrl+{c.upper()}" for c in "anqs"},
               # M55: for the games' menus (VM.Desktop takes them only while a game is open)
               "left": "Left", "right": "Right", "up": "Up", "down": "Down", "space": "Space"}
MAX_ACTIONS = 3
MAX_CLICK = 100  # characters of a click's text, as VM.Desktop takes (vm/desktop.py MAX_LINE)
# 12-13: in capitals only, as the prompt writes them, so a line of prose ("Type the total then save.") is passed
# over, not typed; a colon after the verb ("TYPE: 279", as THINK: has one) is dropped
_VERBS = r"(KEY|TYPE|CLICK|NAME|DONE|GIVE\s*UP)"
_VERB = re.compile(_VERBS + r"\b\s*[:：]?\s*(.*)")
_EMPHASIS = re.compile(r"^[*_]{1,2}" + _VERBS + r"(\s*[:：]?)[*_]{1,2}")  # **TYPE** or __KEY:__


def _key(raw: str) -> str | None:
    raw = raw.strip()
    if len(raw) >= 3 and raw[0] == raw[-1] and raw[0] in "'\"`":
        raw = raw[1:-1]
    if len(raw) == 1 and printable(raw):
        return raw
    word = re.sub(r"\s+", "", raw.lower()).replace("control", "ctrl").replace("-", "+")
    return KEY_ALIASES.get(word)


def _unquote(text: str) -> str:
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def parse_actions(text: str) -> tuple[list[Action], str | None]:
    """The commands in a reply (think blocks already stripped), at most ``MAX_ACTIONS``, none after DONE or GIVE
    UP; or an error the model is shown. Lines that are no command (THINK, prose) are passed over."""
    actions: list[Action] = []
    for raw in (text or "").splitlines():
        line = raw.strip().strip("`").strip()
        line = re.sub(r"^(?:[-*•]\s*|\d+[.)]\s*)", "", line)
        line = re.sub(r"^ACTION\s*[:：]\s*", "", line, flags=re.I)
        line = _EMPHASIS.sub(r"\1\2", line)
        match = _VERB.match(line)
        if not match:
            continue
        verb, rest = re.sub(r"\s+", " ", match.group(1).upper()), match.group(2).strip()
        if verb == "KEY":
            key = _key(rest)
            if key is None:
                return [], f"unknown key {rest[:30]!r}: use one of {', '.join(DESK_KEYS)}, or one character"
            actions.append(Action("KEY", key))
        elif verb == "TYPE":
            typed = _unquote(rest).replace("\\n", "\n")
            if not typed:
                return [], "TYPE needs the text to type"
            if not printable(typed):
                return [], "TYPE takes plain ASCII only (letters, digits, punctuation; \\n for Enter)"
            if len(typed) > MAX_TYPE:
                return [], f"TYPE takes at most {MAX_TYPE} characters at a time"
            actions.append(Action("TYPE", typed))
        elif verb == "CLICK":
            line_no = re.fullmatch(r"#\s*(\d{1,3})", rest)
            cell = re.fullmatch(r"[rR](\d{1,2})\s*[cC](\d{1,2})", rest)   # a board's cell, unquoted (12-13)
            quoted = re.fullmatch(r"([\"'])(.+?)\1\s*(\d)?", rest)
            # 12-13: what VM.Desktop would reject (no text, too long, the 0th place) is told to the model here,
            # as a reply that could not be read, never sent: a rejected request would end the session unjudged
            click = quoted.group(2) if quoted else rest
            if line_no:
                actions.append(Action("LINE", n=int(line_no.group(1))))
            elif cell:
                actions.append(Action("CELL", f"r{int(cell.group(1))}c{int(cell.group(2))}"))
            elif not click.strip():
                return [], 'CLICK needs the text to click, as CLICK "Save", or a line, as CLICK #3'
            elif len(click) > MAX_CLICK:
                return [], f"CLICK text is at most {MAX_CLICK} characters: name a short piece of what the screen shows"
            else:
                actions.append(Action("CLICK", click, max(1, int(quoted.group(3) or 1) if quoted else 1)))
        elif verb == "NAME":
            named = re.fullmatch(r"#\s*(\d{1,3})\s+[\"']?([^\"']+?)[\"']?", rest)
            if not named:
                return [], "NAME needs a number and a word, as NAME #7 close"
            word = " ".join(named.group(2).lower().split())
            if not re.fullmatch(r"[a-z0-9 -]{1,24}", word) or len(word.split()) > 3:
                return [], "a NAME is 1-3 plain words (a-z, 0-9, -), at most 24 characters"
            actions.append(Action("NAME", word, int(named.group(1))))
        else:
            actions.append(Action(verb))
        if actions[-1].verb in ("DONE", "GIVE UP") or len(actions) >= MAX_ACTIONS:
            break
    if not actions:
        return [], "no command found: reply with KEY, TYPE, CLICK, NAME, DONE or GIVE UP lines"
    return actions, None


def desk_prompt(screen: dict) -> str:
    """The system prompt: DESK_PROMPT, with EYES_NOTE before its example when the screen comes numbered, and M39's
    words about numbered lines said of the numbered list instead (``M39_WORDS``)."""
    if "scene" not in (screen or {}):
        return DESK_PROMPT
    head, example = DESK_PROMPT.split("For example:", 1)
    for m39, eyes in M39_WORDS:
        head = head.replace(m39, eyes)
    notes = EYES_NOTE + (GRID_NOTE if screen.get("grid") else "") + (MAP_NOTE if screen.get("places") else "")
    return f"{head}{notes}For example:{example}"


def said_as(action: Action, screen: dict) -> str:
    """An action as a done line tells it. 12-13: on a numbered screen by what it pointed at, never as #n: the
    next view numbers afresh, and an old #9 would point at something else."""
    if action.verb not in ("LINE", "NAME") or "scene" not in (screen or {}):
        return action.describe()
    thing = next((e for e in screen.get("elements") or [] if e.get("id") == action.n), None)
    if thing is None:
        what = "a numbered thing"
    else:
        label = thing.get("text") or thing.get("name") or "?"   # 12-14: her word for a picture quoted, as text is
        # 12-14 (review): quoted as the view quotes it (its own double quotes made single, cut after a whole word),
        # so screen text never closes the quote and reads as an action in her own history
        what = f'{thing.get("kind")} {quote(label, 40)}' if label != "?" else f'{thing.get("kind")} ?'
    return f"NAME {what} {action.arg}" if action.verb == "NAME" else f"CLICK {what}"


def done_line(text: str, limit: int = 120) -> str:
    text = re.sub(r"#(?=\d)", "", text)   # no "#5" from a summary either
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


# --------------------------------------------------------------------------- the activity

class _Interrupted(Exception):
    """The session could not go on, and not by its own doing (the VM, the desktop, OCR)."""


class _Rejected(_Interrupted):
    """VM.Desktop rejected a request (``code``): for parameters the model chose, a step not done, not the end."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


# 12-13: the codes of a request whose parameters were wrong; nothing reached the guest
PARAM_CODES = ("INVALID_PARAMS", "INVALID_RANGE", "INVALID_TYPE")


class _SteppedAside(Exception):
    """Someone came (the user, a visitor) or the computer is wanted: the session ends without a verdict."""


class DesktopMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.record``, ``self._did``, ``self.rng``."""

    desktop_on = False            # settings.DESKTOP, set in the daemon only (as the lanes are)
    desktop_every = 4 * 3600.0    # "steady": 2 h live (play 1 h), 4 h while the model is on the Mac
    desktop_steps = 12            # model calls a session, at most
    desktop_retries = 2
    desktop_retry_after = 20 * 60.0

    def _desk(self) -> dict:
        if not self.inner.get("desktop"):
            self.inner["desktop"] = {"level": 1, "streak": 0, "won": 0, "lost": 0, "tries": 0, "failed": 0,
                                     "history": [], "now": None}
        return self.inner["desktop"]

    def should_desktop(self, away: float) -> bool:
        if not self.desktop_on or self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        return (self.clock() - self.inner["last_action"].get("desktop", 0.0) >= self.desktop_every
                and self._can("VM.Desktop"))

    def use_the_computer(self) -> dict | None:
        self.inner["last_action"]["desktop"] = self.clock()
        desk = self._desk()
        task = make_task(self.rng, desk["level"])
        stepped = False
        try:
            result = self._desktop_session(task)
        except _SteppedAside as exc:
            self.log.info("desktop session ended early: %s", exc)
            result, stepped = None, True
        except Exception as exc:  # noqa: BLE001 - a broken session must not stop the drives
            self.log.warning("desktop session failed: %s", exc)
            result = None
        finally:
            desk["now"] = None
        if result is None:
            # it did not get to finish: no verdict, and it comes back sooner (as play)
            if not stepped:
                desk["failed"] = desk.get("failed", 0) + 1
            if stepped or desk["failed"] <= self.desktop_retries:
                self.inner["last_action"]["desktop"] = self.clock() - self.desktop_every + self.desktop_retry_after
            else:
                desk["failed"] = 0
            return None
        desk["failed"] = 0
        good = result["good"]
        desk["tries"] += 1
        desk["won" if good else "lost"] += 1
        climb(desk, good)
        desk["history"] = (desk["history"] + [{"time": self.clock(), "level": task.level, "kind": task.kind,
                                               "good": good, "steps": result["steps"],
                                               "reason": result["reason"]}])[-50:]
        self.inner["outcomes"] = (self.inner["outcomes"] + [[1.0, 0.5] if good else [0.2, 0.5]])[-30:]
        self.request("Memory.Store", {"origin": "did", "text": result["memory"], "kind": "note",
                                      "importance": 0.35}).wait(30)
        if self.record:
            self.record("desktop", {"level": task.level, "kind": task.kind, "good": good, "steps": result["steps"],
                                    "calls": result["calls"], "reason": result["reason"],
                                    "named": result.get("named", 0), "nothing": result.get("nothing", 0),
                                    "expected": task.expected[:200], "got": (result["got"] or "")[:200]})
        self._did("desktop", f"用電腦：{task.short}（第{task.level}級，{'做到了' if good else '沒做到'}）", away=True)
        return result

    # ------------------------------------------------------------------ one session

    def _desk_call(self, params: dict, wait: float = 120.0) -> dict:
        result = self.request("VM.Desktop", {k: v for k, v in params.items() if v is not None}).wait(wait)
        if not result.ok:
            raise _Rejected(f"VM.Desktop {params.get('action')}: {result.code} {result.message}", str(result.code))
        if not isinstance(result.value, dict):
            raise _Interrupted(f"VM.Desktop {params.get('action')}: no value")
        return result.value

    def _desktop_session(self, task: Task) -> dict:
        desk = self._desk()
        # M40: her sight may name an icon while the desktop opens, only when no one is about (12-13)
        names = 1 if not self.held and not self.asleep() else None
        opened = self._desk_call({"action": "open", "app": task.app, "file": task.file, "seed": task.seed,
                                  "names": names}, 120 + VM_BOOT_WAIT)
        try:
            if opened.get("error"):
                raise _Interrupted(f"{task.app} did not open: {opened.get('message', opened['error'])}")
            return self._desktop_steps(task, desk, opened)
        finally:
            try:
                self.request("VM.Desktop", {"action": "close"}).wait(60)
            except Exception:  # noqa: BLE001 - tidying only
                pass

    def _desktop_steps(self, task: Task, desk: dict, opened: dict) -> dict:
        boots, screen = opened.get("boots"), opened.get("screen") or {}
        quiet_since = (self.inner["last_user"], self.inner.get("last_visit"))
        desk["now"] = {"goal": task.short, "level": task.level, "kind": task.kind, "step": 0, "at": self.clock()}
        done: list[str] = []
        note, got, unread, said_done, calls = "", None, 0, 0, 0
        counts = {"named": 0, "nothing": 0}   # M40

        def act(params: dict) -> dict:
            value = self._desk_call(params)
            if value.get("boots") != boots:
                raise _Interrupted("the desktop was reset (the VM booted again)")
            if isinstance(value.get("eyes"), dict):
                desk["eyes"] = value["eyes"]   # M40: for the outlook, which cannot reach the desk (12-13)
            return value

        keep_eyes = opened.get("eyes")
        if isinstance(keep_eyes, dict):
            desk["eyes"] = keep_eyes

        def finish(good: bool, reason: str) -> dict:
            verdict = "做到了" if good else "沒做到"
            memory = (f"我在工作坊的電腦上{task.short}（第 {task.level} 級）：{verdict}，用了 {calls} 步。"
                      + ("" if good or got is None else f"檔案最後寫著：{norm(got)[:80]}"))
            return {"good": good, "steps": calls, "calls": calls, "reason": reason, "got": got, "memory": memory,
                    "level": task.level, "kind": task.kind, **counts}

        for step in range(self.desktop_steps):
            if (self.held or self.asleep()
                    or (self.inner["last_user"], self.inner.get("last_visit")) != quiet_since):
                raise _SteppedAside("someone came, or the computer is wanted")
            desk["now"]["step"] = step + 1
            reply = self.model.chat([{"role": "system", "content": desk_prompt(screen)},
                                     {"role": "user", "content": self._desk_view(task, screen, done, note,
                                                                                 self.desktop_steps - step)}])
            calls += 1
            note = ""
            actions, error = parse_actions(self._clean(reply.content))
            if error:
                unread += 1
                done.append(f"(your reply) -> could not be read: {error}")
                if unread >= 2:
                    got = self._desk_read(task, act)
                    return finish(task.check(got), "two replies could not be read")
                continue
            unread = 0
            ended = None
            shown = screen  # 12-13: CLICK #n means line n of the screen the model was shown, not a later one
            for action in actions:
                if action.verb in ("DONE", "GIVE UP"):
                    ended = action.verb
                    break
                params = self._desk_params(action, shown)
                said = said_as(action, shown)
                if isinstance(params, str):
                    done.append(done_line(f"{said} -> not done: {params}"))
                    break
                try:
                    value = act(params)
                except _Rejected as exc:
                    if exc.code not in PARAM_CODES:
                        raise
                    # 12-13: parameters the model chose that VM.Desktop takes otherwise than the parser does:
                    # one step lost, as an unknown key is, not the session
                    done.append(done_line(f"{said} -> not done: {str(exc).split(': ', 1)[-1]}"))
                    break
                screen = value.get("screen") or screen
                if value.get("error"):
                    done.append(done_line(f"{said} -> not done: {value.get('message') or value['error']}"))
                    break
                change = value.get("change")
                if action.verb == "NAME":
                    counts["named"] += 1
                    done.append(done_line(f"{said} -> ok, remembered"))
                elif isinstance(change, dict):
                    counts["nothing"] += bool(change.get("nothing"))
                    done.append(done_line(f"{said} -> ok, but nothing changed" if change.get("nothing")
                                          else f"{said} -> ok: {change.get('summary', '')}"))
                else:
                    done.append(f"{said} -> ok")
            got = self._desk_read(task, act)
            if task.check(got):
                return finish(True, "done")
            if ended == "GIVE UP":
                return finish(False, "gave up")
            if ended == "DONE":
                said_done += 1
                if said_done >= 2:
                    return finish(False, "said done, but it was not, twice")
                note = ("You said DONE, but it is not: the file reads: "
                        + (repr(norm(got)[:200]) if got is not None else "(the file does not exist)"))
        return finish(False, "out of steps")

    def _desk_read(self, task: Task, act) -> str | None:
        return act({"action": "read", "path": task.path}).get("text")

    @staticmethod
    def _desk_params(action: Action, screen: dict) -> dict | str:
        """The VM.Desktop request for an action, or why there is none. CLICK #n names line n's text, counted
        among the lines that read the same, so it is still a click on text that OCR found. M40: on a numbered
        screen (one with a ``scene``, even an empty one) #n is thing n of that screen instead."""
        if action.verb == "KEY":
            return {"action": "key", "key": action.arg}
        if action.verb == "TYPE":
            return {"action": "type", "text": action.arg}
        if action.verb == "CLICK":
            return {"action": "click", "text": action.arg[:MAX_CLICK], "occurrence": max(1, min(9, action.n))}
        if action.verb == "CELL":   # 12-13 (review): a board's cell; with no board shown, the text as M39 took it
            if "scene" in screen and screen.get("grid"):
                return {"action": "click", "cell": action.arg, "scene": screen["scene"]}
            return {"action": "click", "text": action.arg, "occurrence": 1}
        if "scene" in screen:
            ids = {e.get("id") for e in screen.get("elements") or []}
            if action.n not in ids:
                return f"there is no #{action.n}"
            if action.verb == "NAME":
                return {"action": "name", "element": action.n, "scene": screen["scene"], "text": action.arg}
            return {"action": "click", "element": action.n, "scene": screen["scene"]}
        if action.verb == "NAME":
            return "no numbered things on this screen"
        lines = screen.get("lines") or []
        if not 1 <= action.n <= len(lines):
            return f"there is no line #{action.n} on the screen"
        text = lines[action.n - 1]["text"]
        if not text.strip():
            return f"line #{action.n} is empty"
        same = sum(1 for line in lines[:action.n - 1] if squash(line["text"]) == squash(text))
        return {"action": "click", "text": text, "occurrence": min(9, same + 1)}

    @staticmethod
    def _desk_view(task: Task, screen: dict, done: list[str], note: str, left: int) -> str:
        lines = screen.get("lines") or []
        if screen.get("view") is not None:   # M40: the numbered things in place of the lines
            shown = screen["view"] or "(nothing on the screen)"
            title = "What is on the screen:"
        else:
            shown = "\n".join(f"[{i}] {line['text']}" for i, line in enumerate(lines, 1)) or "(no text on the screen)"
            title = "The screen's text:"
        # 12-13 (field test): with the eyes, the view's own window header names the window in front
        named = screen.get("view") is not None and screen.get("titled")
        window = "" if named else f"Window title: {screen.get('focus') or '(none)'}\n"
        return (f"Task: {task.goal}\n\n{window}"
                f"{title}\n{shown}\n\n"
                + ("What you did so far:\n" + "\n".join(f"- {d}" for d in done[-4:]) + "\n\n" if done else "")
                + (f"{note}\n\n" if note else "")
                + f"Steps left: {left}. Reply with THINK: and then your commands.")

