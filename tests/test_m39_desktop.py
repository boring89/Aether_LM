"""M39 (12-13): Aether uses its VM's desktop like a person (VM.Desktop, the "desktop" activity)."""

from __future__ import annotations

import base64
import os
import random
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.core import AbstractComponent, Result, Schema
from aether.core.component.dmz import DMZ
from aether.drives import desktop as desktop_module
from aether.drives.component import Drives
from aether.drives.desktop import (DESK_PROMPT, WORDS, Action, DesktopMixin, Task, climb, make_task, norm,
                                   parse_actions)
from aether.security import Budgets, Risk
from aether.vm.component import VMComponent
from aether.vm.desktop import (DEPLOYED_OPS, DESK_KEYS, DESK_PATH, MAX_TYPE, find_text, shell_partial_problem,
                               shell_problem, squash)
from aether.vm.machine import VMError
from test_m22 import Clock


# --------------------------------------------------------------------------- pure parts

class ParseTest(unittest.TestCase):
    def test_every_verb_with_or_without_action_prefix(self):
        actions, error = parse_actions('THINK: save it\nACTION: KEY Ctrl+S\nTYPE "hello world"\nCLICK "Save" 2')
        self.assertIsNone(error)
        self.assertEqual([(a.verb, a.arg, a.n) for a in actions],
                         [("KEY", "Ctrl+S", 1), ("TYPE", "hello world", 1), ("CLICK", "Save", 2)])
        actions, _ = parse_actions("CLICK #3\nDONE")
        self.assertEqual([(a.verb, a.n) for a in actions], [("LINE", 3), ("DONE", 1)])
        actions, _ = parse_actions("1. GIVE UP")
        self.assertEqual(actions[0].verb, "GIVE UP")

    def test_key_aliases(self):
        for said, key in (("ctrl+s", "Ctrl+S"), ("Control-S", "Ctrl+S"), ("return", "Enter"), ("ENTER", "Enter"),
                          ("esc", "Escape"), ("backspace", "Backspace"), ("tab", "Tab"), ("ctrl+a", "Ctrl+A"),
                          ("Ctrl + N", "Ctrl+N"), ("ctrl-q", "Ctrl+Q"), ("x", "x"), ("'X'", "X"), (";", ";")):
            actions, error = parse_actions(f"KEY {said}")
            self.assertIsNone(error, said)
            self.assertEqual(actions[0].arg, key, said)

    def test_an_unknown_key_names_the_allowed_ones(self):
        actions, error = parse_actions("KEY Alt+F4")
        self.assertEqual(actions, [])
        for key in DESK_KEYS:
            self.assertIn(key, error)

    def test_type_quotes_and_newlines(self):
        actions, _ = parse_actions('TYPE "line one\\nline two\\n"')
        self.assertEqual(actions[0].arg, "line one\nline two\n")
        actions, _ = parse_actions("TYPE 42")
        self.assertEqual(actions[0].arg, "42")
        self.assertIn("ASCII", parse_actions("TYPE 你好")[1])
        self.assertIn(str(MAX_TYPE), parse_actions("TYPE " + "a" * (MAX_TYPE + 1))[1])
        self.assertIsNotNone(parse_actions("TYPE")[1])

    def test_at_most_three_and_nothing_after_done(self):
        actions, _ = parse_actions("KEY a\nKEY b\nKEY c\nKEY d")
        self.assertEqual([a.arg for a in actions], ["a", "b", "c"])
        actions, _ = parse_actions("KEY a\nDONE\nKEY b")
        self.assertEqual([a.verb for a in actions], ["KEY", "DONE"])

    def test_junk_is_an_error_and_a_think_block_is_stripped(self):
        self.assertEqual(parse_actions("I would like to save the file.")[0], [])
        self.assertIn("no command", parse_actions("I would like to save the file.")[1])
        drives = Drives(clock=lambda: 0.0)
        actions, error = parse_actions(drives._clean("<think>KEY Escape</think>\nKEY Enter"))
        self.assertEqual([a.arg for a in actions], ["Enter"])

    def test_prose_is_passed_over_only_capitals_are_commands(self):
        # 12-13 (review): "Type the total then save." was typed, and pushed the real Ctrl+S past the third action
        actions, error = parse_actions("THINK: sum it\nType the total then save.\nKEY Ctrl+A\nTYPE 245\nKEY Ctrl+S")
        self.assertIsNone(error)
        self.assertEqual([(a.verb, a.arg) for a in actions], [("KEY", "Ctrl+A"), ("TYPE", "245"), ("KEY", "Ctrl+S")])
        actions, error = parse_actions("Key idea: replace all\nDone with typing, now save:\nKEY Ctrl+S")
        self.assertIsNone(error)
        self.assertEqual([(a.verb, a.arg) for a in actions], [("KEY", "Ctrl+S")])
        self.assertIn("no command", parse_actions("Click on the File menu")[1])
        self.assertIn("no command", parse_actions("click #3\ndone")[1])

    def test_a_colon_or_bold_around_the_verb(self):
        for reply, (verb, arg) in (("TYPE: apple river", ("TYPE", "apple river")), ("KEY: Ctrl+S", ("KEY", "Ctrl+S")),
                                   ('CLICK: "Save"', ("CLICK", "Save")), ("**TYPE** apple", ("TYPE", "apple")),
                                   ("- **KEY:** Ctrl+S", ("KEY", "Ctrl+S")), ("__DONE__", ("DONE", "")),
                                   ("TYPE： 279", ("TYPE", "279")), ("TYPE __init__", ("TYPE", "__init__"))):
            actions, error = parse_actions(reply)
            self.assertIsNone(error, reply)
            self.assertEqual((actions[0].verb, actions[0].arg), (verb, arg), reply)

    def test_the_prompt_shows_a_reply_that_parses(self):
        example = DESK_PROMPT.split("For example:\n", 1)[1]
        actions, error = parse_actions(example)
        self.assertIsNone(error)
        self.assertEqual([a.describe() for a in actions], ["KEY Ctrl+A", "TYPE '279'", "KEY Ctrl+S"])

    def test_click_arguments_are_what_vm_desktop_takes(self):
        # 12-13 (review): a 0th place or a long text was rejected by VM.Desktop, which ended the session unjudged
        actions, error = parse_actions('CLICK "Save" 0')
        self.assertIsNone(error)
        self.assertEqual((actions[0].arg, actions[0].n), ("Save", 1))
        for reply in ('CLICK "' + "a" * 101 + '"', "CLICK " + "a" * 101):
            actions, error = parse_actions(reply)
            self.assertEqual(actions, [])
            self.assertIn("at most 100 characters", error)
        self.assertIn("needs the text", parse_actions('CLICK " "')[1])
        self.assertIsNone(parse_actions('CLICK "' + "a" * 100 + '"')[1])
        self.assertEqual(DesktopMixin._desk_params(Action("CLICK", "x" * 150, 0), {}),
                         {"action": "click", "text": "x" * 100, "occurrence": 1})
        self.assertEqual(DesktopMixin._desk_params(Action("CLICK", "x", 12), {})["occurrence"], 9)

    def test_click_on_a_line_names_its_text_counted_among_the_same(self):
        screen = {"lines": [{"text": "Save"}, {"text": "Cancel"}, {"text": "save"}, {"text": "Don't Save"}]}
        self.assertEqual(DesktopMixin._desk_params(Action("LINE", n=3), screen),
                         {"action": "click", "text": "save", "occurrence": 2})
        self.assertEqual(DesktopMixin._desk_params(Action("LINE", n=4), screen)["occurrence"], 1)
        self.assertIn("no line #9", DesktopMixin._desk_params(Action("LINE", n=9), screen))


class FindTextTest(unittest.TestCase):
    LINES = [("File Edit Search View Document Help", 0, 10, 350), ("Save changes to notes.txt?", 100, 200, 260),
             ("Don’t Save", 100, 300, 100), ("Cancel", 300, 300, 60), ("Save", 500, 300, 40)]

    def test_a_whole_line_comes_before_a_part_of_one(self):
        self.assertEqual(find_text(self.LINES, "Save"), (520, 300))  # the button, not "Don't Save"
        self.assertEqual(find_text(self.LINES, "save"), (520, 300))
        self.assertEqual(find_text(self.LINES, "Don't Save"), (150, 300))  # a straight apostrophe finds the curly one

    def test_a_merged_button_row_still_clicks_the_button_named(self):
        # 12-13 (review): OCR may read the quit dialog's buttons as one line; "Save" is then its last word
        row = [("Don’t Save   Cancel   Save", 100, 500, 300)]
        self.assertGreaterEqual(find_text(row, "Save")[0], 350)
        self.assertLess(find_text(row, "Don't Save")[0], 200)
        self.assertGreaterEqual(find_text([("Dont Save Cancel Save", 100, 500, 300)], "save")[0], 350)
        self.assertGreaterEqual(find_text([("Don'tSave Cancel Save", 100, 500, 300)], "Save")[0], 350)
        with self.assertRaises(VMError):  # only "Don't Save" is shown: "Save" is not
            find_text([("Don't Save", 100, 300, 100), ("Cancel", 300, 300, 60)], "Save")

    def test_words_then_parts_then_without_spaces(self):
        lines = [("Search View", 0, 10, 110), ("Searching", 0, 40, 90), ("note s.txt", 0, 70, 100)]
        self.assertEqual(find_text(lines, "Search")[1], 10)  # a whole word first
        self.assertEqual(find_text(lines, "Searc")[1], 10)  # a part: first in reading order
        self.assertEqual(find_text(lines, "Searc", 2)[1], 40)
        self.assertEqual(find_text(lines, "notes.txt")[1], 70)  # OCR put a space in
        self.assertEqual(find_text([("_Save", 0, 5, 50)], "Save"), (25, 5))  # an underlined mnemonic

    def test_occurrences_and_a_proportional_x(self):
        lines = [("one two one", 0, 10, 110), ("one", 200, 50, 30)]
        self.assertEqual(find_text(lines, "one", 1), (215, 50))  # a whole line ranks first
        self.assertEqual(find_text([("one two one", 0, 10, 110)], "one", 2), (95, 10))
        self.assertEqual(find_text([("one two one", 0, 10, 110)], "one", 1), (15, 10))

    def test_not_on_the_screen(self):
        with self.assertRaises(VMError) as caught:
            find_text(self.LINES, "Discard")
        self.assertEqual(caught.exception.code, "NOT_ON_SCREEN")
        with self.assertRaises(VMError):
            find_text(self.LINES, "Save", 9)
        self.assertEqual(squash("  Don’t   _Save "), "don't save")


class ShellGuardTest(unittest.TestCase):
    def test_plain_file_commands_pass(self):
        for line in ("grep -c river desk/list-123.txt > desk/count-456.txt", "cat desk/a.txt | sort | uniq -c",
                     "echo 'two words' >> desk/b.txt", "ls", "pwd", "cd desk", "wc -l desk/a.txt",
                     "head -n 3 desk/a.txt", "cat desk/a.txt | tr a-z A-Z", "grep -e x desk/a.txt", "", "clear",
                     "grep -ce apple desk/x.txt", "grep -eapple desk/x.txt", "grep -c -e apple desk/x.txt",
                     "grep -f desk/p.txt desk/x.txt", "printf hi > desk/a.txt", "cat desk/*.txt", "head -n3 desk/a.txt"):
            self.assertIsNone(shell_problem(line), line)

    def test_what_could_run_anything_or_hang_is_refused(self):
        for line in ("echo hi; ls", "echo hi & ls", "echo $(ls)", "echo `ls`", "cat <(ls)", "ls | sh", "ls | bash",
                     "printf 'x' | sh", "while true", "yes", "cat ../etc/passwd", "cd /", "cd", "cd ..",
                     "cat /etc/passwd", "cat ~/.bashrc", "echo hi || ls", "cat", "cat -", "grep river", "tr a b",
                     "sort > out.txt", "head -n 3", "tail -f desk/a.txt", "echo ${HOME}", "echo !!",
                     "echo \\e]0;x", "wc --files0-from=f", "python3 x.py", "X=1 ls", "echo 'open", "ls >",
                     # 12-13 (review): printf -v sets PROMPT_COMMAND; shlex took a mid-word # for a comment
                     "printf -v PROMPT_COMMAND x", "printf -v PROMPT_COMMAND 'sh desk/a.txt'", "printf -v PATH x",
                     "printf '-v' BASH_ENV x", "cat a#b | sh", "echo x#y | sh", "echo rm -rf x#y | sh", "echo hi > x#y",
                     # globs that an older bash expands to ..
                     "cd .[.]", "cd .?", "cat .[.]/.bashrc", "cd .*", "cat desk/.*",
                     # -e folded into a flag takes the next word: no file is left, so grep would read the keyboard
                     "grep -ce apple", "grep -ve apple", "grep -c -e apple", "grep -f desk/p.txt"):
            self.assertIsNotNone(shell_problem(line), line)

    def test_a_partial_line_is_checked_for_characters(self):
        self.assertIsNone(shell_partial_problem("cat desk/a"))
        self.assertIsNotNone(shell_partial_problem("cat desk/a;"))


class TaskTest(unittest.TestCase):
    RIGHT = {"type-line": lambda t: t.expected, "sum": lambda t: t.expected, "save-as": lambda t: t.expected,
             "terminal": lambda t: t.expected, "sort": lambda t: t.expected}

    def test_every_level_checks_fairly(self):
        for level in range(1, 6):
            goals = set()
            for seed in range(20):
                task = make_task(random.Random(seed), level)
                self.assertEqual(task.level, level)
                goals.add(task.goal)
                right = task.expected
                for variant in (right, right + "\n", right.replace("\n", "\r\n") + "\r\n",
                                "\n".join(l + "  " for l in right.split("\n"))):
                    self.assertTrue(task.check(variant), (level, seed, variant))
                self.assertFalse(task.check(None))
                self.assertFalse(task.check(""))
                self.assertFalse(task.check(right + "x"))
                self.assertTrue(all(32 <= ord(c) < 127 or c == "\n" for c in task.goal + task.expected), task.goal)
                self.assertNotIn('"', task.goal + task.expected)
                self.assertTrue(DESK_PATH.fullmatch(task.path), task.path)
                for path in task.seed:
                    self.assertTrue(DESK_PATH.fullmatch(path), path)
                if task.file:
                    self.assertTrue(DESK_PATH.fullmatch(task.file))
            self.assertGreaterEqual(len(goals), 3, level)
            self.assertEqual(make_task(random.Random(7), level), make_task(random.Random(7), level))

    def test_what_each_level_asks(self):
        sum_task = make_task(random.Random(1), 2)
        numbers = [int(n) for n in sum_task.seed[sum_task.file].split()]
        self.assertEqual(sum_task.expected, str(sum(numbers)))
        self.assertTrue(all(10 <= n <= 99 for n in numbers))
        self.assertIn(f"holds {len(numbers)} numbers", sum_task.goal)
        sort_task = make_task(random.Random(1), 3)
        words = sort_task.seed[sort_task.file].split()
        self.assertNotEqual(words, sorted(words))
        self.assertTrue(sort_task.check(" " + "\n\n".join(sorted(words))))
        save_as = make_task(random.Random(1), 4)
        self.assertNotIn(save_as.path, save_as.seed)
        self.assertIn(f"/srv/world/{save_as.path}", save_as.goal)
        terminal = make_task(random.Random(1), 5)
        self.assertEqual((terminal.app, terminal.file), ("xterm", None))
        listed = next(iter(terminal.seed.values())).split()
        word = re.search(r"contain the word (\w+)", terminal.goal).group(1)
        self.assertEqual(terminal.expected, str(sum(word in line for line in listed)))  # grep -c agrees
        self.assertEqual(terminal.expected, str(listed.count(word)))  # and grep -xc, and the eye

    def test_no_word_holds_another(self):
        self.assertEqual([(a, b) for a in WORDS for b in WORDS if a != b and a in b], [])
        self.assertTrue(all(len(w) >= 4 and w.isascii() for w in WORDS))
        self.assertEqual(norm("a  \r\nb\n\n"), "a\nb")


class LadderTest(unittest.TestCase):
    def test_two_up_two_down_within_one_to_five(self):
        state = {"level": 1, "streak": 0}
        climb(state, True)
        self.assertEqual(state["level"], 1)
        climb(state, True)
        self.assertEqual(state, {"level": 2, "streak": 0})
        climb(state, False)
        climb(state, False)
        self.assertEqual(state["level"], 1)
        climb(state, False)
        climb(state, False)
        self.assertEqual(state["level"], 1)
        state = {"level": 5, "streak": 1}
        climb(state, True)
        self.assertEqual(state["level"], 5)


# --------------------------------------------------------------------------- VM.Desktop in the component

class FakeGuest:
    """The workshop VM as VMComponent sees it, answering only the deployed agent's ops (no fs.sync)."""

    host = "local"

    def __init__(self, directory: Path):
        self.dir = directory
        self.cpus, self.memory_mb, self.console = 2, 768, []
        self.running, self.starts = False, 0
        self.ops: list[tuple[str, dict]] = []
        self.files: dict[str, bytes] = {}
        self.focus, self.lines, self.captures = "", [], 0
        self.titles: list[str] = []  # the window titles of the next captures, then the last stays
        self.fail = None             # an op -> VMError to raise

    def provisioned(self): return True
    def alive(self): return self.running
    def renew(self, golden): self.files = {}
    def start(self, network=False): self.running, self.starts = True, self.starts + 1
    def stop(self, timeout=30.0): self.running = False
    def wait_agent(self, timeout=180.0): return {"pid": 1}
    def snapshots(self): return []

    def call(self, op, **params):
        self.ops.append((op, params))
        if op not in DEPLOYED_OPS:
            raise VMError("UNKNOWN_OP", f"unknown op {op!r}")
        if self.fail and op in self.fail:
            raise self.fail[op]
        if op == "display.capture":
            self.captures += 1
            if self.titles:
                self.focus = self.titles.pop(0)
            png = base64.b64encode(f"screen {self.captures}".encode()).decode()
            return {"width": 1024, "height": 768, "frame": self.captures, "focus": self.focus, "pointer": [0, 0],
                    "png": png}
        if op == "fs.write":
            self.files[params["path"]] = base64.b64decode(params["data"])
            return {"bytes": len(self.files[params["path"]])}
        if op == "fs.read":
            if params["path"] not in self.files:
                raise VMError("BAD_REQUEST", f"FileNotFoundError: [Errno 2] No such file: {params['path']!r}")
            return {"data": base64.b64encode(self.files[params["path"]]).decode()}
        if op == "py.run":
            return {"code": 0, "stdout": "", "stderr": ""}
        return {}

    def sent(self, *ops):
        return [(op, p) for op, p in self.ops if op in ops]


class VMDesktopComponentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.guest = FakeGuest(self.tmp)
        self.vm = self.component()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def component(self, fresh=True, **kw):
        component = VMComponent(self.guest, open_apps=(), fresh_from=object() if fresh else None, on_demand=True,
                                reader=lambda png, w, h: list(self.guest.lines), **kw)
        component.push = lambda *a, **k: None
        component.desk.sleep = lambda s: None
        return component

    def desk(self, **params):
        return self.vm.on_request("VM.Desktop", params)

    def open_mousepad(self, file="desk/apple-123.txt", seed=None):
        self.guest.titles = ["", "", f"{file.rsplit('/', 1)[-1]} - Mousepad"]
        return self.desk(action="open", app="mousepad", file=file, seed=seed or {file: "1\n2\n"})

    def test_open_writes_the_seed_launches_and_waits_for_its_window(self):
        self.guest.lines = [("File Edit Search View Document Help", 0, 10, 350), ("1", 0, 40, 8)]
        result = self.open_mousepad()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(self.guest.starts, 1)  # booted on demand
        self.assertEqual(result.value["boots"], 1)
        self.assertEqual(result.value["screen"]["focus"], "apple-123.txt - Mousepad")
        self.assertEqual([l["text"] for l in result.value["screen"]["lines"]], ["File Edit Search View Document Help", "1"])
        self.assertEqual(self.guest.files["desk/apple-123.txt"], b"1\n2\n")
        self.assertEqual(self.guest.sent("fs.mkdir"), [("fs.mkdir", {"path": "desk"})])
        self.assertEqual(self.guest.sent("app.launch"), [("app.launch", {"app": "mousepad", "file": "desk/apple-123.txt"})])
        self.assertEqual(self.guest.captures, 3)

    def test_a_window_with_another_title_is_not_its_window(self):
        self.guest.titles = ["notes.txt - Mousepad"]  # a leftover window in front
        result = self.desk(action="open", app="mousepad", file="desk/apple-123.txt")
        self.assertTrue(result.ok)
        self.assertEqual(result.value["error"], "NOT_OPEN")
        self.assertEqual(self.guest.captures, self.vm.desk.open_polls)
        self.assertEqual(self.guest.files["desk/apple-123.txt"], b"")  # the file is there, so Ctrl+S saves in place

    def test_a_click_names_text_and_the_component_finds_where(self):
        self.open_mousepad()
        self.guest.lines = [("Save changes?", 100, 200, 130), ("Don’t Save", 100, 300, 100), ("Save", 500, 300, 40)]
        result = self.desk(action="click", text="Save")
        self.assertTrue(result.ok)
        self.assertEqual(self.guest.sent("hid.click")[-1], ("hid.click", {"x": 520, "y": 300}))
        result = self.desk(action="click", text="Discard")
        self.assertEqual(result.value["error"], "NOT_ON_SCREEN")  # a value: the model can try something else
        self.assertEqual(len(self.guest.sent("hid.click")), 1)

    def test_keys_text_paths_and_seeds_are_checked(self):
        self.open_mousepad()
        for params in ({"action": "key", "key": "Alt+F4"}, {"action": "key", "key": "é"},
                       {"action": "type", "text": "x" * (MAX_TYPE + 1)}, {"action": "type", "text": "tab\there"},
                       {"action": "type", "text": "你好"}, {"action": "read", "path": "../etc/passwd"},
                       {"action": "read", "path": "desk/a.py"},
                       {"action": "open", "app": "mousepad", "file": "/home/aether/.bashrc"},
                       {"action": "open", "app": "firefox"},
                       {"action": "open", "app": "xterm", "file": "desk/a.txt"},
                       {"action": "open", "app": "mousepad", "seed": {f"desk/s{i}.txt": "" for i in range(4)}},
                       {"action": "open", "app": "mousepad", "seed": {"desk/s.txt": "x" * 2001}}):
            result = self.desk(**params)
            self.assertFalse(result.ok, params)
            self.assertEqual(result.code, "INVALID_PARAMS", params)
        self.assertEqual(self.guest.sent("hid.key", "hid.type"), [])
        result = self.desk(action="key", key="Ctrl+S")
        self.assertTrue(result.ok)
        self.assertEqual(self.guest.sent("hid.key"), [("hid.key", {"key": "Ctrl+S"})])

    def test_read_gives_the_text_or_none(self):
        self.open_mousepad()
        self.assertEqual(self.desk(action="read", path="desk/apple-123.txt").value["text"], "1\n2\n")
        self.assertIsNone(self.desk(action="read", path="desk/missing.txt").value["text"])

    def terminal(self):
        self.guest.titles = ["", "aether@debian: /srv/world"]  # Debian's bash names the window
        self.guest.lines = [("aether@debian:/srv/world$", 0, 10, 200)]
        result = self.desk(action="open", app="xterm", seed={"desk/list-1.txt": "apple\nriver\napple\n"})
        self.assertTrue(result.ok, result.message)
        self.assertNotIn("error", result.value)
        return result

    def test_the_terminal_checks_each_line_before_a_byte_is_typed(self):
        self.terminal()
        self.assertEqual(self.guest.sent("app.launch"), [("app.launch", {"app": "xterm"})])
        ok = self.desk(action="type", text="grep -c apple desk/list-1.txt > desk/count-2.txt\n")
        self.assertNotIn("error", ok.value)
        refused = [
            {"action": "type", "text": "ls | sh\n"},
            {"action": "type", "text": "printf x | sh\n"},
            {"action": "type", "text": "echo ok\nls | bash\n"},  # a bad second line stops the first too
            {"action": "type", "text": "cat\n"},
            {"action": "type", "text": "cd /\n"},
            {"action": "type", "text": "cd ..\n"},
            {"action": "key", "key": "Ctrl+A"},
            {"action": "key", "key": "Tab"},
            {"action": "key", "key": "Escape"},
            {"action": "key", "key": "Ctrl+S"},
        ]
        for params in refused:
            result = self.desk(**params)
            self.assertTrue(result.ok, params)
            self.assertEqual(result.value["error"], "NOT_ALLOWED", params)
        self.assertEqual(len(self.guest.sent("hid.type")), 1)
        self.assertEqual(self.guest.sent("hid.key"), [("hid.key", {"key": "Enter"})])  # the allowed line's newline

    def test_a_line_built_one_key_at_a_time_is_checked_as_a_whole(self):
        self.terminal()
        for c in "ls ":
            self.assertNotIn("error", self.desk(action="key", key=c).value)
        self.assertEqual(self.desk(action="key", key=";").value["error"], "NOT_ALLOWED")  # never typed
        self.assertEqual(self.desk(action="key", key="&").value["error"], "NOT_ALLOWED")
        for c in "| s":
            self.desk(action="key", key=c)
        self.assertEqual(self.vm.desk.pending, "ls | s")
        self.assertEqual(self.desk(action="type", text="h\n").value["error"], "NOT_ALLOWED")
        self.assertEqual(self.desk(action="key", key="h").value.get("error"), None)
        self.assertEqual(self.desk(action="key", key="Enter").value["error"], "NOT_ALLOWED")  # "ls | sh"
        for _ in range(4):
            self.desk(action="key", key="Backspace")
        self.assertEqual(self.vm.desk.pending, "ls ")
        self.assertNotIn("error", self.desk(action="key", key="Enter").value)
        self.assertEqual(self.vm.desk.pending, "")
        typed = "".join(p["key"] for _, p in self.guest.sent("hid.key") if len(p["key"]) == 1)
        self.assertNotIn(";", typed)
        self.assertNotIn("&", typed)

    def test_a_terminal_is_open_once_its_prompt_is_drawn(self):
        # 12-13 (live on the G16): the title comes before bash's prompt; an empty first screen told the model nothing
        reads = iter([[], [], [("aether@debian:/srv/world$", 0, 10, 200)]])
        self.vm.desk.reader = lambda png, w, h: next(reads, [("aether@debian:/srv/world$", 0, 10, 200)])
        self.guest.titles = ["aether@debian: /srv/world"]
        result = self.desk(action="open", app="xterm")
        self.assertNotIn("error", result.value)
        self.assertEqual([line["text"] for line in result.value["screen"]["lines"]], ["aether@debian:/srv/world$"])

    def test_a_terminal_only_on_a_fresh_desktop_and_nothing_after_it(self):
        self.open_mousepad()
        self.assertEqual(self.guest.starts, 1)
        self.terminal()  # after mousepad: the workshop boots again first
        self.assertEqual(self.guest.starts, 2)
        self.assertEqual(self.vm.boots, 2)
        self.open_mousepad()  # after a terminal: again
        self.assertEqual(self.guest.starts, 3)
        self.assertFalse(self.vm.desk.xterm)
        self.vm.on_request("VM.Run", {"name": "p.py", "code": "print(1)"})  # a program could write ~/.bashrc
        self.vm.desk.reset(self.vm.boots)
        self.terminal()
        self.assertEqual(self.guest.starts, 4)

    def test_only_the_fresh_on_demand_workshop_offers_a_desktop(self):
        # 12-13 (review): on the Operator's body VM (AETHER_BODY=vm) it would type into the user's world, and quit
        # its notes.txt on close
        def offered(component):
            dmz = DMZ("VM")
            component.define(dmz)
            return "VM.Desktop" in dmz.capabilities
        self.assertTrue(offered(self.vm))
        self.assertFalse(offered(VMComponent(self.guest)))  # as application.py builds the body VM
        self.assertFalse(offered(self.component(fresh=False)))
        self.assertFalse(offered(VMComponent(self.guest, fresh_from=object())))  # fresh, but not on demand
        for vm in (VMComponent(self.guest), self.component(fresh=False)):
            vm.push = lambda *a, **k: None
            for params in ({"action": "open", "app": "mousepad", "file": "desk/a.txt"}, {"action": "close"}):
                result = vm.on_request("VM.Desktop", params)
                self.assertEqual((result.ok, result.code), (False, "NOT_ALLOWED"), params)
        self.assertEqual(self.guest.sent("app.launch", "hid.key", "hid.type", "hid.click"), [])
        self.assertEqual(self.guest.starts, 0)

    def test_only_open_boots_the_vm(self):
        self.open_mousepad()
        self.guest.running = False  # stopped for idleness between two steps
        for params in ({"action": "key", "key": "a"}, {"action": "look"}, {"action": "type", "text": "x"},
                       {"action": "click", "text": "Save"}, {"action": "read", "path": "desk/apple-123.txt"}):
            result = self.desk(**params)
            self.assertEqual((result.ok, result.code), (False, "DESKTOP_GONE"), params)
        self.assertTrue(self.desk(action="close").ok)
        self.assertEqual(self.guest.starts, 1)

    def test_a_failed_disk_is_not_acted_on_twice(self):
        self.open_mousepad()
        self.guest.fail = {"hid.key": VMError("BAD_REQUEST", "OSError: [Errno 5] Input/output error")}
        result = self.desk(action="key", key="a")
        self.assertFalse(result.ok)
        self.assertEqual(len(self.guest.sent("hid.key")), 1)  # rebooted, not retried on the fresh desktop
        self.assertEqual(self.guest.starts, 2)

    def test_close_escapes_quits_and_discards(self):
        self.open_mousepad()
        self.guest.lines = [("Save changes to apple-123.txt?", 0, 200, 250), ("Don’t Save", 100, 300, 100),
                            ("Save", 500, 300, 40)]
        self.assertTrue(self.desk(action="close").ok)
        self.assertEqual([p["key"] for _, p in self.guest.sent("hid.key")], ["Escape", "Ctrl+Q"])
        self.assertEqual(self.guest.sent("hid.click"), [("hid.click", {"x": 150, "y": 300})])

    def test_it_sends_only_ops_the_deployed_guest_has(self):
        self.open_mousepad()
        self.guest.lines = [("Save", 500, 300, 40)]
        self.desk(action="look")
        self.desk(action="key", key="Ctrl+A")
        self.desk(action="type", text="42\n")
        self.desk(action="click", text="Save")
        self.desk(action="read", path="desk/apple-123.txt")
        self.desk(action="close")
        self.terminal()
        self.desk(action="type", text="ls\n")
        self.desk(action="close")
        sent = {op for op, _ in self.guest.ops}
        self.assertLessEqual(sent, DEPLOYED_OPS)
        self.assertNotIn("fs.sync", sent)
        self.assertIn("hid.type", sent)

    def test_results_carry_the_boot(self):
        self.open_mousepad()
        self.assertEqual(self.desk(action="look").value["boots"], 1)

    def test_the_settle_waits_for_a_dialog_only_after_keys_that_bring_one(self):
        self.open_mousepad()
        before = self.guest.captures
        self.desk(action="key", key="a")
        self.assertEqual(self.guest.captures, before + 1)
        self.desk(action="key", key="Ctrl+S")  # nothing changes on this fake screen: it polls, then gives up
        self.assertEqual(self.guest.captures, before + 2 + self.vm.desk.settle_polls)


# --------------------------------------------------------------------------- the activity

class FakeDesk(AbstractComponent):
    """VM.Desktop over a pretend Mousepad: a buffer, a selection, Ctrl+S, Ctrl+N and a Save As dialog."""

    name = "VM"

    def __init__(self):
        super().__init__()
        self.files: dict[str, str] = {}
        self.boots, self.requests = 1, []
        self.refuse_open, self.reset_after, self.reject_click = False, None, False
        self.doc, self.buffer, self.selected, self.dialog, self.name_typed = None, "", False, False, ""

    def define(self, dmz):
        opt = lambda t: Schema(t, optional=True)  # noqa: E731
        dmz.capability("VM.Desktop", Schema.struct(action=str, app=opt(str), file=opt(str), seed=opt(dict),
                                                   key=opt(str), text=opt(str), occurrence=opt(int), path=opt(str),
                                                   element=opt(int), scene=opt(int), names=opt(int)),
                       "desktop", Risk.MEDIUM)

    def screen(self):
        lines = ["File Edit Search View Document Help"] + self.buffer.split("\n")
        if self.dialog:
            lines += ["Save As", f"Name: {self.name_typed}", "Cancel", "Save"]
        title = f"{'*' if self.doc and self.files.get(self.doc) != self.buffer else ''}" \
                f"{(self.doc or 'Untitled 1').rsplit('/', 1)[-1]} - Mousepad"
        return {"focus": title, "frame": len(self.requests), "lines": [{"text": l, "x": 0, "y": 0, "w": 0} for l in lines]}

    def save_as(self):
        self.doc = self.name_typed.strip().removeprefix("/srv/world/")
        self.files[self.doc] = self.buffer
        self.dialog, self.name_typed = False, ""

    def on_request(self, name, params):
        self.requests.append(dict(params))
        if self.reset_after is not None and len(self.requests) > self.reset_after:
            self.boots = 2
        action = params["action"]
        if action == "open":
            if self.refuse_open:
                return self.reject("AGENT_UNAVAILABLE", "the VM did not come up")
            self.files.update(params.get("seed") or {})
            self.doc = params.get("file")
            self.buffer = self.files.get(self.doc, "") if self.doc else ""
        elif action == "key":
            key = params["key"]
            if key == "Ctrl+A":
                self.selected = True
            elif key == "Ctrl+S":
                if self.doc:
                    self.files[self.doc] = self.buffer
                else:
                    self.dialog = True
            elif key == "Ctrl+N":
                self.doc, self.buffer = None, ""
            elif key == "Enter" and self.dialog:
                self.save_as()
            elif key == "Enter":
                self.buffer += "\n"
            elif len(key) == 1:
                self.buffer += key
        elif action == "type":
            text = params["text"]
            if self.dialog:
                self.name_typed += text.split("\n")[0]
                if "\n" in text:
                    self.save_as()
            elif self.selected:
                self.buffer, self.selected = text, False
            else:
                self.buffer += text
        elif action == "click":
            if self.reject_click:
                return self.reject("INVALID_PARAMS", "click names the text to click (what the screen shows)")
            if not any(params["text"] in l["text"] for l in self.screen()["lines"]):
                return Result.completed(source=self.name, value={"screen": self.screen(), "error": "NOT_ON_SCREEN",
                                                                 "boots": self.boots})
        elif action == "read":
            return Result.completed(source=self.name, value={"text": self.files.get(params["path"]),
                                                             "boots": self.boots})
        elif action == "close":
            return Result.completed(source=self.name, value={"boots": self.boots})
        return Result.completed(source=self.name, value={"screen": self.screen(), "boots": self.boots})


class Typist:
    """The model at the keyboard: answers the desktop prompt from a script; anything else with "ok"."""

    def __init__(self):
        self.replies: list[str] = []
        self.prompts: list[list[dict]] = []
        self.on_call = None

    def chat(self, messages, tools=None):
        if messages[0]["content"].startswith("你正在用一台電腦"):
            self.prompts.append(messages)
            if self.on_call:
                self.on_call(len(self.prompts))
            return ModelReply(self.replies.pop(0) if self.replies else "THINK: hmm\nKEY Tab")
        return ModelReply("ok")


LINE_TASK = Task(1, "type-line", "mousepad", "desk/apple-100.txt", {"desk/apple-100.txt": ""}, "desk/apple-100.txt",
                 "Type this line into it:\nhello brave world\nthen save it with Ctrl+S.", "打一行字並存檔",
                 "hello brave world")
SAVE_AS_TASK = Task(4, "save-as", "mousepad", "desk/scratch-100.txt", {"desk/scratch-100.txt": ""},
                    "desk/river-200.txt", "Make a new document ... /srv/world/desk/river-200.txt", "開新文件並另存成新檔",
                    "line one\nline two")


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Typist()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.vm = FakeDesk()
        self.app.core.register(self.vm)
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.tick_interval = 3600
        drives.clock = self.clock
        drives.rng = random.Random(5)
        drives.desktop_on = True
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        drives.should_sleep = lambda away: False
        self.task = mock.patch.object(desktop_module, "make_task", lambda rng, level: LINE_TASK)
        self.task.start()
        self.app.start()

    def tearDown(self):
        self.task.stop()
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def memories(self, prefix):
        return [r.text for r in self.app.memory.store.recent(50) if r.text.startswith(prefix)]

    def test_a_task_done_is_checked_and_counted(self):
        self.model.replies = ["THINK: type and save\nTYPE hello brave world\nKEY Ctrl+S"]  # no DONE needed
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"])
        self.assertEqual((result["calls"], result["reason"]), (1, "done"))
        desk = self.drives.inner["desktop"]
        self.assertEqual((desk["won"], desk["tries"], desk["lost"], desk["now"]), (1, 1, 0, None))
        self.assertEqual(self.drives.inner["outcomes"][-1], [1.0, 0.5])
        logged = self.app.identity.log.last("desktop")["data"]
        self.assertEqual((logged["good"], logged["kind"], logged["level"], logged["got"]),
                         (True, "type-line", 1, "hello brave world"))
        self.assertTrue(self.memories("我在工作坊的電腦上打一行字並存檔（第 1 級）：做到了"))
        self.assertIn("用電腦：打一行字並存檔（第1級，做到了）", self.drives.inner["doings"][-1][1])
        self.assertEqual(self.vm.requests[-1], {"action": "close"})
        status = self.drives.on_request("Drives.Status", None).value["desktop"]
        self.assertEqual((status["won"], status["tries"], status["now"]), (1, 1, None))
        system, user = self.model.prompts[0][0]["content"], self.model.prompts[0][1]["content"]
        self.assertEqual(system, DESK_PROMPT)
        self.assertIn("[1] File Edit Search View Document Help", user)
        self.assertIn("Window title: apple-100.txt - Mousepad", user)
        self.assertIn("hello brave world", user)
        self.assertIsInstance(user, str)  # text only: no image goes to the model

    def test_a_wrong_answer_is_a_failure_after_two_dones(self):
        self.model.replies = ["TYPE hello world\nKEY Ctrl+S\nDONE", "DONE"]
        result = self.drives.use_the_computer()
        self.assertFalse(result["good"])
        self.assertEqual((result["calls"], result["reason"]), (2, "said done, but it was not, twice"))
        self.assertIn("You said DONE, but it is not: the file reads: 'hello world'", self.model.prompts[1][1]["content"])
        self.assertEqual(self.drives.inner["outcomes"][-1], [0.2, 0.5])
        self.assertEqual(self.drives.inner["desktop"]["lost"], 1)
        self.assertTrue(self.memories("我在工作坊的電腦上打一行字並存檔（第 1 級）：沒做到"))

    def test_giving_up_is_a_failure(self):
        self.model.replies = ["GIVE UP"]
        result = self.drives.use_the_computer()
        self.assertEqual((result["good"], result["reason"], result["calls"]), (False, "gave up", 1))

    def test_its_model_calls_are_capped(self):
        result = self.drives.use_the_computer()  # it only ever presses Tab
        self.assertEqual((result["good"], result["reason"]), (False, "out of steps"))
        self.assertEqual(len(self.model.prompts), self.drives.desktop_steps)
        self.assertLessEqual(self.drives.desktop_steps, 30)
        self.assertIn("Steps left: 1.", self.model.prompts[-1][1]["content"])

    def test_two_unreadable_replies_end_it(self):
        self.model.replies = ["I think I will type now.", "Still thinking."]
        result = self.drives.use_the_computer()
        self.assertEqual((result["good"], result["calls"]), (False, 2))
        self.assertIn("could not be read", self.model.prompts[1][1]["content"])

    def test_a_desktop_that_did_not_open_is_tried_again_sooner_without_a_verdict(self):
        drives, desk_vm = self.drives, self.vm
        desk_vm.refuse_open = True
        now = self.clock.t
        self.assertIsNone(drives.use_the_computer())
        self.assertEqual(drives.inner["outcomes"], [])
        self.assertEqual(drives.inner["desktop"]["failed"], 1)
        self.assertEqual(drives.inner["last_action"]["desktop"], now - drives.desktop_every + drives.desktop_retry_after)
        self.assertIsNone(drives.inner["desktop"]["now"])
        self.assertEqual(self.model.prompts, [])
        drives.use_the_computer()
        drives.use_the_computer()  # the retries are used up: the usual gap, and the count starts again
        self.assertEqual(drives.inner["desktop"]["failed"], 0)
        self.assertEqual(drives.inner["last_action"]["desktop"], now)
        desk_vm.refuse_open = False
        drives.inner["desktop"]["failed"] = 2
        self.model.replies = ["TYPE hello brave world\nKEY Ctrl+S"]
        self.assertTrue(drives.use_the_computer()["good"])
        self.assertEqual(drives.inner["desktop"]["failed"], 0)

    def test_a_desktop_reset_midway_is_no_verdict(self):
        self.vm.reset_after = 2  # open, then one key: the VM booted again under it
        self.model.replies = ["KEY h\nKEY i"]
        self.assertIsNone(self.drives.use_the_computer())
        self.assertEqual(self.drives.inner["outcomes"], [])
        self.assertEqual(self.drives.inner["desktop"]["failed"], 1)

    def test_a_model_that_breaks_leaves_nothing_half_done(self):
        def broken(n):
            self.assertEqual(self.drives.inner["desktop"]["now"]["step"], 1)  # what it is doing, meanwhile
            raise RuntimeError("the model went away")
        self.model.on_call = broken
        self.assertIsNone(self.drives.use_the_computer())
        self.assertIsNone(self.drives.inner["desktop"]["now"])
        self.assertEqual(self.drives.inner["desktop"]["failed"], 1)
        self.assertEqual(self.vm.requests[-1], {"action": "close"})

    def test_it_steps_aside_when_the_user_comes_back(self):
        def user_comes(n):
            self.drives.inner["last_user"] = self.clock.t + 1
        self.model.on_call = user_comes
        self.assertIsNone(self.drives.use_the_computer())
        self.assertEqual(len(self.model.prompts), 1)
        self.assertEqual(self.drives.inner["outcomes"], [])
        desk = self.drives.inner["desktop"]
        self.assertEqual((desk["failed"], desk["tries"], desk["level"], desk["streak"]), (0, 0, 1, 0))

    def test_a_save_as_ends_with_enter_in_the_dialog(self):
        self.task.stop()
        self.task = mock.patch.object(desktop_module, "make_task", lambda rng, level: SAVE_AS_TASK)
        self.task.start()
        self.model.replies = ["KEY Ctrl+N\nTYPE line one\\nline two\nKEY Ctrl+S",
                              "TYPE /srv/world/desk/river-200.txt\nKEY Enter"]
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"], result)
        self.assertEqual(result["calls"], 2)
        self.assertIn("[4] Save As", self.model.prompts[1][1]["content"])

    def test_click_by_line_number_and_a_miss_is_told(self):
        self.model.replies = ["CLICK #1\nCLICK \"Nowhere\"", "TYPE hello brave world\nKEY Ctrl+S"]
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"])
        clicks = [r for r in self.vm.requests if r["action"] == "click"]
        self.assertEqual(clicks[0], {"action": "click", "text": "File Edit Search View Document Help", "occurrence": 1})
        self.assertIn('CLICK "Nowhere" -> not done', self.model.prompts[1][1]["content"])

    def test_click_by_line_number_means_the_screen_it_was_shown(self):
        # 12-13 (review): after a TYPE in the same reply the lines had moved, and #2 named another line
        task = Task(1, "type-line", "mousepad", "desk/apple-100.txt", {"desk/apple-100.txt": "first\nsecond"},
                    "desk/apple-100.txt", "Swap the lines.", "打一行字並存檔", "second\nfirst")
        with mock.patch.object(desktop_module, "make_task", lambda rng, level: task):
            self.model.replies = ["KEY Ctrl+A\nTYPE second\\nfirst\nCLICK #2", "KEY Ctrl+S"]
            self.assertTrue(self.drives.use_the_computer()["good"])
        self.assertIn("[2] first", self.model.prompts[0][1]["content"])  # what it was shown
        clicks = [r for r in self.vm.requests if r["action"] == "click"]
        self.assertEqual(clicks, [{"action": "click", "text": "first", "occurrence": 1}])  # not "second"

    def test_a_click_vm_desktop_rejects_is_a_step_not_done(self):
        # 12-13 (review): a rejected parameter ended the session with no verdict
        self.vm.reject_click = True
        self.model.replies = ['CLICK "Save"', "TYPE hello brave world\nKEY Ctrl+S"]
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"])
        self.assertIn('CLICK "Save" -> not done: INVALID_PARAMS', self.model.prompts[1][1]["content"])
        self.assertEqual(self.drives.inner["desktop"]["failed"], 0)

    def test_two_failures_lower_the_level(self):
        self.drives._desk()["level"] = 2
        for _ in range(2):
            self.model.replies = ["GIVE UP"]
            self.assertFalse(self.drives.use_the_computer()["good"])
        desk = self.drives.inner["desktop"]
        self.assertEqual((desk["level"], desk["streak"], desk["lost"]), (1, 0, 2))

    def test_two_successes_raise_the_level(self):
        for _ in range(2):
            self.model.replies = ["TYPE hello brave world\nKEY Ctrl+S"]
            self.vm.files.clear()
            self.drives.use_the_computer()
        self.assertEqual(self.drives.inner["desktop"]["level"], 2)

    def test_when_it_is_done_and_when_not(self):
        drives = self.drives
        self.assertFalse(drives.should_desktop(0))  # the user is here
        self.assertTrue(drives.should_desktop(3600))
        drives.desktop_on = False
        self.assertFalse(drives.should_desktop(3600))
        drives.desktop_on = True
        with mock.patch.object(drives, "_can", lambda capability: capability != "VM.Desktop"):
            self.assertFalse(drives.should_desktop(3600))
        drives.inner["last_action"]["desktop"] = self.clock.t
        self.assertFalse(drives.should_desktop(3600))

    def test_the_drives_do_it_when_alone_and_nothing_else_is_due(self):
        drives = self.drives
        drives.play_cooldown = drives.exam_every = 10 ** 9
        self.model.replies = ["TYPE hello brave world\nKEY Ctrl+S"]
        self.assertNotIn("desktop", drives.regulate())  # the user is here
        self.clock.t += 15 * 60
        drives.update()
        self.assertIn("desktop", drives.regulate())
        self.assertEqual(drives.inner["desktop"]["won"], 1)

    def test_the_outlook_shows_it_and_why_not(self):
        def row():
            return {e["what"].split(" ")[0]: e for e in self.drives.outlook()}["desktop"]
        self.clock.t += 3600
        self.assertEqual(row()["what"], "desktop (level 1)")
        self.assertTrue(row()["due"])
        self.drives.desktop_on = False
        self.assertEqual((row()["why"], row()["due"]), ("off", False))
        self.drives.desktop_on = True
        with mock.patch.object(self.drives, "_can", lambda capability: False):
            self.assertEqual(row()["why"], "no workshop")


class RestartTest(unittest.TestCase):
    def test_a_session_cut_off_is_not_under_way_after_a_restart(self):
        # 12-13 (review): drives.json is saved mid-session; a stop or a crash left "now" set for hours
        import json
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        path = tmp / "drives.json"
        desk = {"level": 3, "streak": 1, "won": 4, "lost": 2, "tries": 6, "failed": 0, "history": [],
                "now": {"goal": "把字照字母排好", "level": 3, "kind": "sort", "step": 4, "at": 5.0}}
        path.write_text(json.dumps({"desktop": desk}))
        drives = Drives(clock=lambda: 10.0, path=path)
        self.assertIsNone(drives.inner["desktop"]["now"])
        self.assertEqual((drives.inner["desktop"]["level"], drives.inner["desktop"]["won"]), (3, 4))
        self.assertIsNone(Drives(clock=lambda: 10.0, path=tmp / "none.json").inner["desktop"])


# --------------------------------------------------------------------------- whole sessions, the real VM.Desktop

class WorkshopGuest(FakeGuest):
    """FakeGuest with a pretend Mousepad and a pretend bash behind the deployed ops, so that whole sessions run
    through the real VMComponent and Desk: its schema, its rules and the terminal's guard."""

    def __init__(self, directory: Path):
        super().__init__(directory)
        self.start_fresh()

    def start_fresh(self):
        self.app, self.doc, self.buffer, self.selected, self.line = None, None, "", False, ""
        self.shell: list[str] = []  # the lines bash ran
        self.draw()

    def start(self, network=False):
        super().start(network)
        self.start_fresh()

    def draw(self):
        if self.app == "mousepad":
            saved = self.files.get(self.doc, b"").decode()
            self.focus = f"{'*' if saved != self.buffer else ''}{self.doc.rsplit('/', 1)[-1]} - Mousepad"
            texts = ["File Edit Search View Document Help"] + self.buffer.split("\n")
        elif self.app == "xterm":
            self.focus, texts = "aether@debian: /srv/world", [f"aether@debian:/srv/world$ {self.line}"]
        else:
            self.focus, texts = "", []
        self.lines = [(t, 0, 10 + 20 * i, 8 * len(t)) for i, t in enumerate(texts) if t.strip()]

    def put(self, text):
        self.buffer = text if self.selected else self.buffer + text
        self.selected = False

    def run(self, command):
        self.shell.append(command)
        grep = re.fullmatch(r"grep -c (\w+) (desk/\S+) > (desk/\S+)", command.strip())
        if grep:
            lines = self.files[grep.group(2)].decode().split("\n")
            self.files[grep.group(3)] = f"{sum(grep.group(1) in l for l in lines)}\n".encode()

    def call(self, op, **params):
        value = super().call(op, **params)
        if op == "app.launch":
            self.app, self.doc = params["app"], params.get("file")
            self.buffer = self.files.get(self.doc, b"").decode() if self.doc else ""
        elif op == "hid.key" and self.app == "mousepad":
            key = params["key"]
            if key == "Ctrl+A":
                self.selected = True
            elif key == "Ctrl+S":
                self.files[self.doc] = self.buffer.encode()
            elif key == "Ctrl+Q":
                self.app = None
            elif len(key) == 1 or key == "Enter":
                self.put("\n" if key == "Enter" else key)
        elif op == "hid.type" and self.app == "mousepad":
            self.put(params["text"].replace("\n", ""))  # as on the G16: GTK drops xdotool's typed newline
        elif op == "hid.type" and self.app == "xterm":
            *whole, self.line = (self.line + params["text"]).split("\n")
            for command in whole:
                self.run(command)
        elif op == "hid.key" and self.app == "xterm" and params["key"] == "Enter":
            command, self.line = self.line, ""
            self.run(command)
        self.draw()
        return value


class TypedNewlineTest(unittest.TestCase):
    """12-13 (end to end on the G16): a typed newline is an Enter key, since Mousepad ignores xdotool's."""

    def test_each_newline_is_sent_as_enter(self):
        from aether.vm.desktop import Desk
        sent = []

        class VM:
            def call(self, op, **params):
                sent.append((op, params))
                if op == "display.capture":
                    return {"width": 1024, "height": 768, "frame": len(sent), "focus": "x - Mousepad",
                            "pointer": [0, 0], "png": ""}
                return {}

        desk = Desk(reader=lambda png, w, h: [], sleep=lambda s: None)
        desk.serve(VM(), "type", {"text": "hello\n\nworld\n"})
        acts = [(op, p.get("text") or p.get("key")) for op, p in sent if op in ("hid.type", "hid.key")]
        self.assertEqual(acts, [("hid.type", "hello"), ("hid.key", "Enter"), ("hid.key", "Enter"),
                                ("hid.type", "world"), ("hid.key", "Enter")])


class Golden:
    def provisioned(self): return True


class RealDeskSessionTest(unittest.TestCase):
    """12-13 (review): sessions from Drives through the real VM.Desktop, one task kind per level."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Typist()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.guest = WorkshopGuest(self.tmp)
        self.vm = VMComponent(self.guest, open_apps=(), fresh_from=Golden(), on_demand=True,
                              reader=lambda png, w, h: list(self.guest.lines))
        self.vm.desk.sleep = lambda s: None
        self.app.core.register(self.vm)
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.tick_interval = 3600
        drives.clock = self.clock
        drives.rng = random.Random(5)
        drives.desktop_on = True
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        drives.should_sleep = lambda away: False
        self.tasks: list[Task] = []
        self.script = lambda task: []
        real = desktop_module.make_task

        def making(rng, level):
            task = real(rng, level)
            self.tasks.append(task)
            self.model.replies = self.script(task)
            return task
        self.patch = mock.patch.object(desktop_module, "make_task", making)
        self.patch.start()
        self.app.start()

    def tearDown(self):
        self.patch.stop()
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def at_level(self, level):
        self.drives._desk()["level"] = level

    def test_a_sum_through_the_real_component(self):
        self.at_level(2)
        self.script = lambda task: [f"THINK: add\nKEY Ctrl+A\nTYPE {task.expected}\nKEY Ctrl+S"]
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"], result)
        self.assertEqual((self.tasks[-1].kind, result["calls"]), ("sum", 1))
        self.assertIn("[1] File Edit Search View Document Help", self.model.prompts[0][1]["content"])
        self.assertLessEqual({op for op, _ in self.guest.ops}, DEPLOYED_OPS)

    def test_a_sort_with_a_bad_click_first(self):
        # a 0th place and a long click are told to the model, and the session goes on to its verdict
        self.at_level(3)
        self.script = lambda task: ['CLICK "Nowhere" 0', 'CLICK "' + "a" * 150 + '"',
                                    "KEY Ctrl+A\nTYPE " + task.expected.replace("\n", "\\n") + "\nKEY Ctrl+S"]
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"], result)
        self.assertEqual((self.tasks[-1].kind, result["calls"]), ("sort", 3))
        self.assertIn('CLICK "Nowhere" -> not done', self.model.prompts[1][1]["content"])
        self.assertIn("at most 100 characters", self.model.prompts[2][1]["content"])
        self.assertEqual(self.drives.inner["desktop"]["failed"], 0)

    def test_a_terminal_task_the_guard_refuses_first(self):
        self.at_level(5)

        def script(task):
            listed = next(iter(task.seed))
            word = re.search(r"contain the word (\w+)", task.goal).group(1)
            return [f"TYPE cat {listed} | sh\\n", f"TYPE grep -c {word} {listed} > {task.path}\\n"]
        self.script = script
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"], result)
        self.assertEqual((self.tasks[-1].kind, result["calls"]), ("terminal", 2))
        self.assertIn("-> not done: sh: not a command the terminal allows", self.model.prompts[1][1]["content"])
        self.assertEqual(len(self.guest.shell), 2)  # the refused line never reached bash
        self.assertTrue(self.guest.shell[0].startswith("grep -c "))
        self.assertEqual(self.guest.shell[1], "exit")  # the close
        self.assertEqual(self.guest.sent("app.launch")[-1][1], {"app": "xterm"})

    def test_two_failures_at_level_two_bring_it_back_to_one(self):
        self.at_level(2)
        self.script = lambda task: ["GIVE UP"]
        for _ in range(2):
            self.assertFalse(self.drives.use_the_computer()["good"])
        self.assertEqual(self.drives.inner["desktop"]["level"], 1)
        self.assertEqual([t.kind for t in self.tasks], ["sum", "sum"])


class SettingsTest(unittest.TestCase):
    def test_on_by_default_but_only_in_the_daemon(self):
        from aether.config import settings
        if "AETHER_DESKTOP" not in os.environ:
            self.assertTrue(settings.DESKTOP)
        self.assertFalse(Drives(clock=lambda: 0.0).desktop_on)
        from aether import daemon
        import inspect
        self.assertIn("app.drives.desktop_on = settings.DESKTOP", inspect.getsource(daemon.run))

    def test_drives_may_use_it_and_it_is_paced_with_play(self):
        from aether.app.application import default_policy
        from aether.drives.component import PACES
        self.assertIn("desktop_every", PACES["steady"])
        policy = default_policy()
        self.assertTrue(policy.is_allowed("Drives", "EXEC", "VM.Desktop"))
        self.assertFalse(policy.is_allowed("Drives", "EXEC", "VM.Restore"))  # nothing wider than asked


if __name__ == "__main__":
    unittest.main()
