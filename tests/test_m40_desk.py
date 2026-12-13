"""M40 (12-13): the eyes wired into the desk (VM.Desktop) and the desktop activity, with fake eyes and guests."""

from __future__ import annotations

import base64
import copy
import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from aether.core import Result
from aether.drives.desktop import (DESK_PROMPT, EYES_NOTE, GRID_NOTE, M39_WORDS, MAP_NOTE, Action, DesktopMixin,
                                   Task, desk_prompt, done_line, parse_actions)
from aether.perception.eyes.eyes import Eyes
from aether.perception.eyes.kit import VERSION, EyesKit
from aether.perception.eyes.render import render
from aether.perception.eyes.scene import Element, Scene, build_scene
from aether.perception.eyes.vocab import Vocabulary
from aether.perception.vision import PerceptionError
from aether.vm.desktop import DEPLOYED_OPS, Desk, Refused, effect
from aether.vm.machine import VMError
from test_m39_desktop import LINE_TASK, FakeDesk, FakeGuest

FIXTURES = Path(__file__).parent / "fixtures"
DH = "0001130705130101"


def element(kind, text="", box=(0, 0, 10, 10), number=0, state=(), dh="", click=None):
    e = Element(kind, text, tuple(state), box)
    e.id, e.dh = number, dh
    e.click = click or (box[0] + box[2] // 2, box[1] + box[3] // 2)
    return e


def made(*elements, top=None, focus="notes.txt - Mousepad", lines=(("File Edit", 10, 10, 80),)) -> Scene:
    return Scene(0, focus, 1024, 768, list(elements), list(lines), [], None, top)


def save_screen(top=None, save_at=(480, 280)):
    return made(element("window", "notes.txt - Mousepad", (100, 100, 600, 400)),
                element("button", "Save", (save_at[0], save_at[1], 60, 30), 1),
                element("icon", "", (680, 104, 12, 12), 2, dh=DH),
                element("text", "hello", (120, 200, 40, 12), 3), top=top)


class FakeVM:
    def __init__(self, focus="notes.txt - Mousepad"):
        self.ops: list[tuple[str, dict]] = []
        self.focus, self.captures = focus, 0

    fail_capture = 0   # the capture that raises the guest's error (0: none)

    def call(self, op, **params):
        self.ops.append((op, params))
        if op == "display.capture":
            self.captures += 1
            if self.captures == self.fail_capture:
                raise VMError("AGENT_ERROR", "Input/output error")
            return {"width": 1024, "height": 768, "frame": self.captures, "focus": self.focus, "pointer": [0, 0],
                    "png": base64.b64encode(f"screen {self.captures}".encode()).decode()}
        return {}

    def sent(self, *ops):
        return [(op, p) for op, p in self.ops if op in ops]


class FakeVocab:
    def __init__(self):
        self.saves = []

    def save(self, force=False):
        self.saves.append(force)


class FakeEyes:
    """Scenes handed out in turn (the last one again and again), diffs from a list of box lists."""

    def __init__(self, *scenes, boxes=()):
        self.scenes = list(scenes)
        self.boxes = list(boxes)
        self.calls: list[str] = []
        self.fail_see = 0
        self.up = True
        self.vocab = FakeVocab()
        self.named: list[tuple] = []
        self.effects: list = []

    def ready(self):
        return self.up

    def see(self, png, width, height, focus="", prev=None):
        self.calls.append("see")
        if self.fail_see:
            self.fail_see -= 1
            raise PerceptionError("EYES_FAILED", "the helper fell over")
        scene = copy.deepcopy(self.scenes[0] if len(self.scenes) == 1 else self.scenes.pop(0))
        return scene.lines, scene, {}

    def view(self, scene):
        return render(scene)

    def diff(self, before, after):
        self.calls.append("diff")
        boxes = self.boxes.pop(0) if self.boxes else []
        if isinstance(boxes, dict):   # a whole difference, as the helper gives it
            return boxes
        return {"boxes": [list(b) + [99] for b in boxes]}

    def name(self, el, word, png=None):
        self.calls.append("name")
        self.named.append((el.id, word))
        return True

    def learn_effect(self, el, effect, png=None):
        self.effects.append((el.id, effect))

    def new_session(self):
        pass

    def flush_names(self, limit=1):
        self.calls.append("flush")
        return 0

    def stats(self):
        return {"known": 3, "tentative": 0, "named_today": 1, "left": 11}


def reader(png, width, height):
    return [("read by the reader", 10, 20, 200)]


class DeskTest(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.vm = FakeVM()

    def desk(self, eyes=None):
        return Desk(reader, sleep=lambda s: None, eyes=eyes, clock=lambda: self.now[0])

    def test_without_eyes_it_is_m39(self):
        desk = self.desk()
        shown, lines = desk.look(self.vm)
        self.assertEqual(set(shown), {"focus", "frame", "lines"})
        self.assertEqual(lines, reader(b"", 0, 0))
        result = desk.serve(self.vm, "key", {"key": "a"})
        self.assertEqual(set(result), {"screen"})
        self.assertEqual(set(result["screen"]), {"focus", "frame", "lines"})

    def test_the_window_in_front_is_named_once(self):
        """12-13 (field test): the view's window header and the prompt's "Window title" line said one title twice;
        with the header naming the focused window, the line is left out. M39's screens (no view) keep it."""
        focused = save_screen()
        focused.elements[0].state = ("focused",)
        shown, _ = self.desk(FakeEyes(focused)).look(self.vm)
        self.assertTrue(shown["titled"])
        user = DesktopMixin._desk_view(LINE_TASK, shown, [], "", 10)
        self.assertNotIn("Window title:", user)
        self.assertEqual(user.count("notes.txt - Mousepad"), 1, user)
        shown, _ = self.desk(FakeEyes(save_screen())).look(self.vm)   # no window matched the focus
        self.assertFalse(shown["titled"])
        self.assertIn("Window title: notes.txt - Mousepad", DesktopMixin._desk_view(LINE_TASK, shown, [], "", 10))
        shown, _ = self.desk().look(self.vm)
        self.assertIn("Window title: notes.txt - Mousepad", DesktopMixin._desk_view(LINE_TASK, shown, [], "", 10))

    def test_a_misread_title_is_the_focused_window(self):
        """12-14 (live trial): OCR read the title "*/sv/world/...", which held not the focus "*/srv/world/..." whole:
        the window was not focused, so the prompt said both the OCR title and the exact one. The window most like the
        focus takes the focus's own title."""
        focus = "*/srv/world/desk/words-577.txt - Mousepad"
        recorded = json.loads((FIXTURES / "eyes" / "live-words-typed.json").read_text())
        self.assertIn("*/sv/world", " ".join(line["t"] for line in recorded["lines"]), "OCR misreads it")
        shown, _ = self.desk(FakeEyes(build_scene(recorded, focus))).look(FakeVM(focus))
        self.assertTrue(shown["titled"])
        user = DesktopMixin._desk_view(LINE_TASK, shown, [], "", 10)
        self.assertNotIn("Window title:", user)
        self.assertNotIn("/sv/", user)
        self.assertEqual(user.count(focus), 1, user)

    def test_a_look_numbers_the_screen(self):
        desk = self.desk(FakeEyes(save_screen()))
        shown, lines = desk.look(self.vm)
        self.assertEqual(shown["scene"], 1)
        self.assertEqual([(e["id"], e["kind"], e["text"]) for e in shown["elements"]],
                         [(1, "button", "Save"), (2, "icon", ""), (3, "text", "hello")])
        self.assertIn('#1 button "Save"', shown["view"])
        self.assertFalse(shown["eyes_off"])
        self.assertEqual(shown["lines"], [{"text": "File Edit", "x": 10, "y": 10, "w": 80}])
        self.assertEqual(desk.look(self.vm)[0]["scene"], 2, "never reused")
        self.assertEqual(desk.serve(self.vm, "look", {})["eyes"],
                         {"on": True, "cooling": False, "known": 3, "named_today": 1})

    def test_a_click_where_nothing_changed_uses_the_point_it_had(self):
        eyes = FakeEyes(save_screen(), boxes=[[], [[480, 280, 60, 30]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        result = desk.serve(self.vm, "click", {"element": 1, "scene": number})
        self.assertEqual(self.vm.sent("hid.click"), [("hid.click", {"x": 510, "y": 295})])
        self.assertEqual(eyes.calls, ["see", "diff", "diff", "see"], "no read before the click")
        self.assertIn("change", result)
        self.assertEqual(set(result["change"]), {"summary", "nothing", "appeared", "gone", "changed"})

    def test_a_click_after_a_change_finds_it_again(self):
        eyes = FakeEyes(save_screen(), save_screen(save_at=(500, 290)), boxes=[[[470, 270, 100, 60]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        desk.serve(self.vm, "click", {"element": 1, "scene": number})
        self.assertEqual(self.vm.sent("hid.click"), [("hid.click", {"x": 530, "y": 305})])

    def test_a_gone_screen_or_number_is_told_not_raised(self):
        desk = self.desk(FakeEyes(save_screen()))
        number = desk.look(self.vm)[0]["scene"]
        gone = desk.serve(self.vm, "click", {"element": 1, "scene": number + 5})
        self.assertEqual(gone["error"], "NOT_ON_SCREEN")
        self.assertIn("look again", gone["message"])
        missing = desk.serve(self.vm, "click", {"element": 9, "scene": number})
        self.assertEqual((missing["error"], missing["message"]), ("NOT_ON_SCREEN", "there is no #9 on that screen"))
        self.assertEqual(self.vm.sent("hid.click"), [])

    def test_a_click_names_text_or_a_thing_not_both(self):
        desk = self.desk(FakeEyes(save_screen()))
        number = desk.look(self.vm)[0]["scene"]
        for params in ({"text": "Save", "element": 1, "scene": number}, {}, {"element": 1},
                       {"element": 0, "scene": number}, {"element": "1", "scene": number}):
            with self.assertRaises(Refused) as caught:
                desk.serve(self.vm, "click", params)
            self.assertEqual(caught.exception.code, "INVALID_PARAMS", params)

    def test_a_stale_click_under_a_new_menu_is_refused(self):
        """CLICK #2 opened File; CLICK #9 from the old screen would land on a menu item (12-13)."""
        covered = save_screen(top=(450, 250, 200, 200))
        covered.elements.insert(1, element("menu", "File", (450, 250, 200, 200)))
        eyes = FakeEyes(save_screen(), covered, boxes=[[[450, 250, 200, 200]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        result = desk.serve(self.vm, "click", {"element": 1, "scene": number})
        self.assertEqual((result["error"], result["message"]),
                         ("NOT_ON_SCREEN", "covered by a menu/dialog; look again"))
        self.assertEqual(self.vm.sent("hid.click"), [])

    def test_a_stale_click_behind_a_new_dialog_is_refused(self):
        """12-13 (field test): what lies behind a dialog in front has no number; CLICK #1 of the screen before the
        dialog finds its Save there and is told why it cannot be clicked."""
        behind = save_screen()
        save = behind.elements[1]
        save.id, save.extra["behind"] = 0, True
        behind.elements.append(element("window", "Save Changes", (300, 300, 200, 100)))
        behind.elements.append(element("button", "Cancel", (320, 360, 60, 30), 1))
        eyes = FakeEyes(save_screen(), behind, boxes=[[[300, 300, 200, 100]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        result = desk.serve(self.vm, "click", {"element": 1, "scene": number})
        self.assertEqual((result["error"], result["message"]),
                         ("NOT_ON_SCREEN", "behind a dialog; answer the dialog first"))
        self.assertEqual(self.vm.sent("hid.click"), [])

    def test_three_like_icons_each_click_its_own(self):
        def icons(dx=0, spacing=40):
            return made(*[element("icon", "", (100 + dx + i * spacing, 100, 12, 12), i + 1, dh=DH) for i in range(3)])

        eyes = FakeEyes(icons(), icons(), boxes=[[[90, 90, 140, 40]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        desk.serve(self.vm, "click", {"element": 2, "scene": number})
        self.assertEqual(self.vm.sent("hid.click")[-1], ("hid.click", {"x": 146, "y": 106}))
        eyes = FakeEyes(icons(), icons(dx=100, spacing=100), boxes=[[[90, 90, 400, 40]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        result = desk.serve(self.vm, "click", {"element": 2, "scene": number})
        self.assertEqual(result["error"], "NOT_ON_SCREEN")
        eyes = FakeEyes(icons(), icons(spacing=16), boxes=[[[90, 90, 140, 40]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        result = desk.serve(self.vm, "click", {"element": 2, "scene": number})
        self.assertIn("cannot be told apart", result["message"])

    def test_failing_eyes_fall_back_to_the_reader_then_rest(self):
        eyes = FakeEyes(save_screen())
        eyes.fail_see = 3
        desk = self.desk(eyes)
        for _ in range(3):
            shown, lines = desk.look(self.vm)
            self.assertEqual(lines, reader(b"", 0, 0))
            self.assertTrue(shown["eyes_off"])
            self.assertNotIn("scene", shown)
        self.assertEqual(eyes.calls, ["see"] * 3)
        desk.look(self.vm)
        self.assertEqual(eyes.calls, ["see"] * 3, "resting for 600 s")
        self.assertTrue(desk.eyes_status()["cooling"])
        self.now[0] += 601
        self.assertIn("scene", desk.look(self.vm)[0])

    def test_settle_polls_the_diff_and_reads_once(self):
        eyes = FakeEyes(save_screen())
        desk = self.desk(eyes)
        desk.look(self.vm)
        eyes.calls.clear()
        result = desk.serve(self.vm, "key", {"key": "Enter"})
        self.assertEqual(eyes.calls, ["diff"] * 5 + ["see"])
        self.assertTrue(result["change"]["nothing"])
        self.assertEqual(result["change"]["summary"], "nothing changed")
        eyes.calls.clear()
        desk.serve(self.vm, "type", {"text": "abc"})
        self.assertEqual(eyes.calls, ["diff", "see"], "no polls when no change is awaited")

    def test_naming_a_thing(self):
        eyes = FakeEyes(save_screen())
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        before = len(self.vm.ops)
        result = desk.serve(self.vm, "name", {"element": 2, "scene": number, "text": "Close"})
        self.assertEqual((result["named"], eyes.named), ("close", [(2, "close")]))
        self.assertEqual(len(self.vm.ops), before, "no guest op")
        text = desk.serve(self.vm, "name", {"element": 3, "scene": number, "text": "hello"})
        self.assertEqual(text["error"], "NOT_AN_ICON")
        with self.assertRaises(Refused):
            desk.serve(self.vm, "name", {"element": 2, "scene": number, "text": "close!"})

    def test_names_only_on_an_open_that_asks_and_never_on_close(self):
        eyes = FakeEyes(save_screen())
        desk = self.desk(eyes)
        self.vm.focus = "apple-1.txt - Mousepad"
        desk.serve(self.vm, "open", {"app": "mousepad", "file": "desk/apple-1.txt"})
        self.assertNotIn("flush", eyes.calls)
        desk.serve(self.vm, "open", {"app": "mousepad", "file": "desk/apple-1.txt", "names": 1})
        self.assertEqual(eyes.calls.count("flush"), 1)
        desk.app = "mousepad"
        desk.serve(self.vm, "close", {})
        self.assertEqual(eyes.calls.count("flush"), 1)
        self.assertEqual(eyes.vocab.saves, [True], "the counts are kept at close")
        self.assertLessEqual({op for op, _ in self.vm.ops}, DEPLOYED_OPS)

    def test_a_text_click_lands_on_the_words_own_box(self):
        s = save_screen()
        s.lines = [("Do you want to save", 100, 206, 300)]
        s.words = [("Do", (100, 200, 20, 12)), ("you", (124, 200, 30, 12)), ("want", (160, 200, 40, 12)),
                   ("to", (205, 200, 15, 12)), ("save", (225, 200, 175, 12))]
        desk = self.desk(FakeEyes(s))
        desk.serve(self.vm, "click", {"text": "save"})
        self.assertEqual(self.vm.sent("hid.click"), [("hid.click", {"x": 312, "y": 206})])

    # --- 12-13: the review's findings ---

    def test_a_blinker_is_learned_while_settling(self):
        """A small box that changes and changes back is learned, not reported, and the wait goes on."""
        blink = (400, 300, 10, 14)
        eyes = FakeEyes(save_screen(), boxes=[[blink], [], [blink], []])
        desk = self.desk(eyes)
        desk.look(self.vm)
        result = desk.serve(self.vm, "key", {"key": "Enter"})
        self.assertEqual(desk.blinkers.current(), [blink])
        self.assertEqual(result["change"]["summary"], "nothing changed")
        self.assertEqual(eyes.calls.count("diff"), 5, "polled to the end, not stopped by the blink")

    def test_a_small_change_that_holds_is_a_change(self):
        typed = (400, 300, 10, 14)
        eyes = FakeEyes(save_screen(), boxes=[[typed], [typed]])
        desk = self.desk(eyes)
        desk.look(self.vm)
        desk.serve(self.vm, "key", {"key": "Enter"})
        self.assertEqual(desk.blinkers.current(), [])
        self.assertEqual(eyes.calls[-3:], ["diff", "diff", "see"])

    def test_a_quick_click_reports_against_the_newest_screen(self):
        """TYPE then CLICK #2 of the screen shown first: the click's change is measured from what TYPE left."""
        def typed(text, width):
            s = save_screen()
            s.elements[3] = element("text", text, (120, 200, width, 12), 3)
            return s

        after = typed("hello", 40)
        after.diff = {"boxes": [[120, 200, 80, 12, 99]]}
        eyes = FakeEyes(save_screen(), typed("hello world", 80), after,
                        boxes=[[[120, 200, 80, 12]], [], [[120, 200, 80, 12]]])
        desk = self.desk(eyes)
        number = desk.look(self.vm)[0]["scene"]
        desk.serve(self.vm, "type", {"text": " world"})
        result = desk.serve(self.vm, "click", {"element": 2, "scene": number})
        self.assertEqual(self.vm.sent("hid.click")[-1], ("hid.click", {"x": 686, "y": 110}), "the old point")
        self.assertEqual(result["change"]["summary"], '"hello world" now reads "hello"')
        self.assertEqual(eyes.effects, [(2, None)], "nothing from the earlier TYPE is learned as the icon's effect")

    def test_a_click_reads_again_when_the_diff_cannot_be_trusted(self):
        """A resized frame, 64 boxes, or a caret-sized change on the thing itself: the full read decides."""
        for diff in ({"resized": True, "frac": 1.0, "boxes": []},
                     {"frac": 0.01, "boxes": [[i * 9, 700, 4, 4, 16] for i in range(64)]},
                     [[684, 104, 8, 8]]):
            eyes = FakeEyes(save_screen(), boxes=[diff])
            desk = self.desk(eyes)
            number = desk.look(self.vm)[0]["scene"]
            eyes.calls.clear()
            desk.serve(self.vm, "click", {"element": 2, "scene": number})
            self.assertEqual(eyes.calls[:2], ["diff", "see"], diff)

    def test_a_guest_error_while_settling_is_not_the_eyes(self):
        eyes = FakeEyes(save_screen())
        desk = self.desk(eyes)
        desk.look(self.vm)
        self.vm.fail_capture = 2
        with self.assertRaises(VMError):
            desk.serve(self.vm, "key", {"key": "Enter"})
        self.assertEqual((desk.eyes_fails, self.vm.captures), (0, 2), "not counted, not captured again")

    def test_a_text_click_on_an_unchanged_screen_reads_nothing(self):
        eyes = FakeEyes(save_screen())
        desk = self.desk(eyes)
        desk.look(self.vm)
        eyes.calls.clear()
        desk.serve(self.vm, "click", {"text": "Edit"})
        self.assertEqual(eyes.calls[:2], ["diff", "diff"], "a diff, no read, before the click")
        self.assertEqual(eyes.calls.count("see"), 1, "only the settle's read")
        self.assertEqual(len(self.vm.sent("hid.click")), 1)
        eyes = FakeEyes(save_screen(), boxes=[[[100, 100, 300, 200]]])
        desk = self.desk(eyes)
        desk.look(self.vm)
        eyes.calls.clear()
        desk.serve(self.vm, "click", {"text": "Edit"})
        self.assertEqual(eyes.calls[:2], ["diff", "see"], "changed: read again, from the same capture")

    def test_a_map_says_its_places_and_the_prompt_explains_them(self):
        """12-14 (field test): a view with places on a map ("x4 y7 of 10") or a map drawn in characters ("@ col
        16") is flagged, and only then does the prompt say how to read them."""
        for name, places in (("P4", True), ("P1", True), ("mousepad", False), ("xterm", False)):
            desk = Desk(reader, sleep=lambda s: None, eyes=Eyes(RecordedKit(name), Vocabulary(None)))
            shown = desk.look(self.vm)[0]
            self.assertEqual(bool(shown.get("places")), places, name)
            self.assertEqual(MAP_NOTE in desk_prompt(shown), places, name)

    def test_a_board_cell_is_clicked_by_name(self):
        desk = Desk(reader, sleep=lambda s: None, eyes=Eyes(RecordedKit("A"), Vocabulary(None)))
        shown = desk.look(self.vm)[0]
        self.assertEqual(shown["grid"], "8x8")
        desk.serve(self.vm, "click", {"cell": "r4c4", "scene": shown["scene"]})
        self.assertEqual(self.vm.sent("hid.click"), [("hid.click", {"x": 256, "y": 256})])
        far = desk.serve(self.vm, "click", {"cell": "r9c1", "scene": shown["scene"]})
        self.assertEqual((far["error"], far["message"]),
                         ("NOT_ON_SCREEN", "there is no r9c1 on that board (r1c1 to r8c8)"))
        for bad in ({"cell": "a1", "scene": shown["scene"]}, {"cell": "r1c1"},
                    {"cell": "r1c1", "text": "x", "scene": shown["scene"]}):
            with self.assertRaises(Refused):
                desk.serve(self.vm, "click", bad)
        plain = self.desk(FakeEyes(save_screen()))
        number = plain.look(self.vm)[0]["scene"]
        self.assertEqual(plain.serve(self.vm, "click", {"cell": "r1c1", "scene": number})["message"],
                         "there is no board on that screen")

    def test_ocr_failing_in_the_helper_falls_back_to_the_reader(self):
        """eyes.swift exits 1 when Vision's text request fails (as vision.swift does): M39's reader is used."""
        tmp = Path(tempfile.mkdtemp())
        try:
            stub = tmp / "aether-eyes"
            stub.write_text("#!/bin/sh\necho 'ocr failed: out of memory' >&2\nexit 1\n")
            stub.chmod(0o755)
            desk = self.desk(Eyes(EyesKit(binary=stub), Vocabulary(None)))
            shown, lines = desk.look(self.vm)
            self.assertEqual((lines, shown["eyes_off"], desk.eyes_fails), (reader(b"", 0, 0), True, 1))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class BlockingKit:
    def __init__(self, fail=False):
        self.go, self.fail = threading.Event(), fail

    def ready(self):
        return self.go.is_set() and not self.fail

    def ensure(self):
        self.go.wait(10)
        if self.fail:
            raise PerceptionError("BUILD_FAILED", "no compiler")

    def close(self):
        pass


class RecordedKit:
    """The helper's recorded output for a fixture, as if it had just run."""

    def __init__(self, name):
        self.raw = json.loads((FIXTURES / "eyes" / f"{name}.json").read_text())

    def ready(self):
        return True

    def ensure(self):
        pass

    def parse(self, png, prev=None, **kw):
        return self.raw

    def diff(self, a, b):
        return {"v": self.raw["v"], "diff": {"boxes": [], "frac": 0}}

    def close(self):
        pass


class EffectTest(unittest.TestCase):
    def test_a_clicks_effect_is_read_from_the_summarys_grammar(self):
        """12-13 (field test): the words of change.compare as they are now: each window said once."""
        said = lambda summary: effect({"summary": summary, "nothing": False}, None)  # noqa: E731
        self.assertEqual(said('window "Save As" gone; window "Untitled 1 - Mousepad" in front'), "close")
        self.assertEqual(said('new window "Save As": field "Name:" (focused, empty)'), "opens save as")
        self.assertEqual(said('window now "Untitled 1"; gone: "lapple 12"'), "opens untitled 1")
        self.assertEqual(said('window "Notes" in front'), "opens notes")
        self.assertEqual(said('new menu "File": New, Open (+3)'), "menu")
        self.assertEqual(said('"Sound" now on'), "toggle")
        self.assertIsNone(said('gone: "lapple 12"; appeared: "notes.txt"'))
        self.assertIsNone(effect({"summary": "nothing changed", "nothing": True}, None))


class EyesTest(unittest.TestCase):
    def test_the_compile_is_not_on_the_open_path(self):
        kit = BlockingKit()
        eyes = Eyes(kit, Vocabulary(None))
        start = time.monotonic()
        eyes.start()
        desk = Desk(reader, sleep=lambda s: None, eyes=eyes)
        shown, lines = desk.look(FakeVM())
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(lines, reader(b"", 0, 0))
        self.assertTrue(shown["eyes_off"])
        kit.go.set()
        eyes._thread.join(5)
        self.assertTrue(eyes.ready())

    def test_a_failed_build_turns_them_off_for_the_run(self):
        kit = BlockingKit(fail=True)
        kit.go.set()
        eyes = Eyes(kit, Vocabulary(None))
        eyes.start()
        eyes._thread.join(5)
        self.assertFalse(eyes.ready())
        self.assertIn("BUILD_FAILED", eyes.dead)
        with self.assertRaises(PerceptionError):
            eyes.see(b"png", 1024, 768)

    def test_a_helper_of_another_version_is_not_read(self):
        kit = RecordedKit("mousepad")
        kit.raw = dict(kit.raw, v=VERSION + 1)
        eyes = Eyes(kit, Vocabulary(None))
        with self.assertRaises(PerceptionError) as caught:
            eyes.see(b"png", 1024, 768)
        self.assertEqual(caught.exception.code, "VERSION")
        desk = Desk(reader, sleep=lambda s: None, eyes=eyes)
        shown, lines = desk.look(FakeVM())
        self.assertEqual((lines, shown["eyes_off"]), (reader(b"", 0, 0), True))

    def test_a_newer_source_mid_run_turns_them_aside(self):
        """12-13 (review): a merge into the live checkout: no compile on the action path, M39's lines instead."""
        kit = RecordedKit("mousepad")
        eyes = Eyes(kit, Vocabulary(None))
        self.assertTrue(eyes.ready())
        kit.ready = lambda: False
        self.assertFalse(eyes.ready())
        self.assertTrue(Desk(reader, sleep=lambda s: None, eyes=eyes).look(FakeVM())[0]["eyes_off"])

    def test_see_gives_m39_lines_and_a_scene(self):
        eyes = Eyes(RecordedKit("mousepad-save-as"), Vocabulary(None))
        lines, scene, raw = eyes.see(b"png", 1024, 768, "Save As")
        self.assertEqual(lines, build_scene(raw).lines)
        self.assertGreater(len(scene.numbered()), 20)
        self.assertTrue(eyes.vocab.seen, "the icons were counted")


# --------------------------------------------------------------------------- the activity

class EyedDesk(FakeDesk):
    """M39's fake desktop with numbered screens: #1 is a button, #2 is gone when clicked, #3 is text."""

    def __init__(self):
        super().__init__()
        self.scene, self.numbered = 0, True

    def screen(self):
        shown = super().screen()
        if self.numbered:
            self.scene += 1
            shown.update(scene=self.scene, eyes_off=False,
                         elements=[{"id": 1, "kind": "button", "text": "Save", "state": [], "name": ""},
                                   {"id": 2, "kind": "icon", "text": "", "state": [], "name": ""},
                                   {"id": 3, "kind": "text", "text": "File Edit", "state": [], "name": ""}],
                         view='window "notes"\n#1 button "Save"\n#2 icon ? (top right)\n#3 text "File Edit"')
        return shown

    def on_request(self, name, params):
        if params.get("element") is not None:
            self.requests.append(dict(params))
            n = params["element"]
            value = {"screen": self.screen(), "boots": self.boots,
                     "eyes": {"on": True, "cooling": False, "known": 4, "named_today": 0}}
            if params["action"] == "name":
                if n == 3:
                    value.update(error="NOT_AN_ICON", message="#3 has no picture to name")
                else:
                    value["named"] = params["text"]
            elif n == 2:
                value.update(error="NOT_ON_SCREEN", message="#2 is no longer on screen")
            else:
                value["change"] = {"summary": "menu appeared: New, Open #4", "nothing": False, "appeared": [4],
                                   "gone": [], "changed": []}
            return Result.completed(source=self.name, value=value)
        result = super().on_request(name, params)
        if result.ok and isinstance(result.value, dict) and "screen" in result.value and params["action"] != "open":
            result.value["change"] = {"summary": "nothing changed", "nothing": True, "appeared": [], "gone": [],
                                      "changed": []}
        return result


class ActivityTest(unittest.TestCase):
    def setUp(self):
        import random
        from unittest import mock

        from aether.app.application import Application
        from aether.drives import desktop as desktop_module
        from aether.security import Budgets
        from test_m22 import Clock
        from test_m39_desktop import Typist

        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Typist()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.vm = EyedDesk()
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

    def done_lines(self, call: int) -> list[str]:
        text = self.model.prompts[call][1]["content"]
        part = text.split("What you did so far:\n", 1)[1].split("\n\n", 1)[0] if "What you did so far" in text else ""
        return [line[2:] for line in part.splitlines()]

    def test_numbers_click_things_and_the_session_goes_on_after_a_miss(self):
        self.model.replies = ["THINK: the button\nCLICK #1", "THINK: the icon\nCLICK #2",
                              "THINK: name it\nNAME #3 menu bar", "THINK: name the icon\nNAME #1 save",
                              "TYPE hello brave world\nKEY Ctrl+S"]
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"], result)
        clicks = [r for r in self.vm.requests if r.get("element") is not None]
        self.assertEqual([(r["action"], r["element"]) for r in clicks],
                         [("click", 1), ("click", 2), ("name", 3), ("name", 1)])
        self.assertTrue(all(r["scene"] >= 1 for r in clicks))
        self.assertEqual(self.done_lines(1), ['CLICK button "Save" -> ok: menu appeared: New, Open 4'])
        self.assertEqual(self.done_lines(2)[-1], "CLICK icon ? -> not done: 2 is no longer on screen")
        self.assertEqual(self.done_lines(3)[-1], 'NAME text "File Edit" menu bar -> not done: 3 has no picture to name')
        self.assertEqual(self.done_lines(4)[-1], 'NAME button "Save" save -> ok, remembered')
        for call in range(len(self.model.prompts)):
            for line in self.done_lines(call):
                self.assertNotRegex(line, r"#\d")
                self.assertLessEqual(len(line), 120)
        self.assertEqual((result["named"], result["nothing"]), (1, 2), "TYPE and KEY changed nothing here")
        self.assertEqual(self.drives.inner["desktop"]["eyes"]["known"], 4)
        record = [r for r in self.drives.outlook() if r["what"].startswith("desktop")][0]
        self.assertEqual(record["what"], "desktop (level 1; eyes on (4 known))")

    def test_the_prompt_carries_the_eyes_note_and_the_view(self):
        self.model.replies = ["TYPE hello brave world\nKEY Ctrl+S"]
        self.drives.use_the_computer()
        system, user = self.model.prompts[0][0]["content"], self.model.prompts[0][1]["content"]
        self.assertTrue(system.startswith("你正在用一台電腦"))
        self.assertIn(EYES_NOTE + "For example:", system)
        self.assertIn('#1 button "Save"', user)
        self.assertNotIn("[1]", user)
        self.assertEqual(self.vm.requests[0].get("names"), 1)

    def test_when_the_eyes_fail_mid_session_numbers_are_lines_again(self):
        def blind(call):
            if call == 1:   # the screen after this reply comes with no numbers
                self.vm.numbered = False
        self.model.on_call = blind
        self.model.replies = ["THINK: look\nKEY Tab", "THINK: line one\nCLICK #1", "TYPE hello brave world\nKEY Ctrl+S"]
        result = self.drives.use_the_computer()
        self.assertTrue(result["good"])
        user = self.model.prompts[1][1]["content"]
        self.assertIn("[1] File Edit Search View Document Help", user)
        texts = [r for r in self.vm.requests if r["action"] == "click"]
        self.assertEqual(texts[-1], {"action": "click", "text": "File Edit Search View Document Help",
                                     "occurrence": 1})

    def test_stepping_aside_asks_for_no_names(self):
        self.drives.held = "the user is here"
        self.drives.use_the_computer()
        self.assertNotIn("names", self.vm.requests[0])


class GrammarTest(unittest.TestCase):
    def test_name_is_parsed_in_capitals_only(self):
        actions, error = parse_actions("THINK: x\nNAME #7 Close Tab")
        self.assertIsNone(error)
        self.assertEqual([(a.verb, a.arg, a.n) for a in actions], [("NAME", "close tab", 7)])
        self.assertEqual(actions[0].describe(), "NAME #7 close tab")
        self.assertEqual(parse_actions("NAME close")[1], "NAME needs a number and a word, as NAME #7 close")
        self.assertIn("1-3 plain words", parse_actions("NAME #2 a b c d")[1])
        self.assertEqual(parse_actions("name #7 close\nKEY Tab")[0][0].verb, "KEY")
        self.assertEqual([a.verb for a in parse_actions("CLICK #3\nDONE")[0]], ["LINE", "DONE"])

    def test_params_on_a_numbered_screen_and_off_it(self):
        numbered = {"scene": 4, "elements": [{"id": 1}, {"id": 2}], "lines": [{"text": "Save"}]}
        params = DesktopMixin._desk_params
        self.assertEqual(params(Action("LINE", n=2), numbered), {"action": "click", "element": 2, "scene": 4})
        self.assertEqual(params(Action("NAME", "close", 1), numbered),
                         {"action": "name", "element": 1, "scene": 4, "text": "close"})
        self.assertEqual(params(Action("LINE", n=9), numbered), "there is no #9")
        self.assertEqual(params(Action("LINE", n=1), {"scene": 5, "elements": [], "lines": [{"text": "a"}]}),
                         "there is no #1", "an empty scene is still a scene")
        plain = {"lines": [{"text": "Save"}]}
        self.assertEqual(params(Action("LINE", n=1), plain), {"action": "click", "text": "Save", "occurrence": 1})
        self.assertEqual(params(Action("NAME", "x", 1), plain), "no numbered things on this screen")

    def test_the_prompt_keeps_its_start_and_example(self):
        self.assertNotIn(EYES_NOTE, DESK_PROMPT)
        self.assertEqual(desk_prompt({"lines": []}), DESK_PROMPT)
        with_eyes = desk_prompt({"scene": 1, "elements": []})
        self.assertTrue(with_eyes.startswith("你正在用一台電腦"))
        self.assertEqual(with_eyes.split("For example:\n")[1], DESK_PROMPT.split("For example:\n")[1])
        self.assertLess(with_eyes.index("NAME #<n>"), with_eyes.index("For example:"))

    def test_the_eyes_prompt_says_numbers_are_things_and_typing_goes_to_the_focus(self):
        """12-14 (live trial): the prompt said both "CLICK #<n> clicks screen line n" and "clicks thing n", and that
        only a text area takes typing; in the Save As dialog she wrote CLICK "4" for the focused name field, then
        clicked her way into a search box. M39's prompt is unchanged; with the eyes its line sentences are said of
        the list, and TYPE goes to the focused field. No app is named in what the eyes add."""
        self.assertEqual(desk_prompt({"lines": []}), DESK_PROMPT)
        with_eyes = desk_prompt({"scene": 1, "elements": []})
        for m39, eyes in M39_WORDS:
            self.assertIn(m39, DESK_PROMPT, "a sentence the eyes replace is M39's own")
            self.assertNotIn(m39, with_eyes)
            self.assertIn(eyes, with_eyes)
        self.assertNotIn("line n", with_eyes)
        self.assertEqual(with_eyes.count("CLICK #<n>"), 1)
        self.assertIn('TYPE goes where the list says "typing goes here": the focused field', EYES_NOTE)
        self.assertIn("In a dialog,\ntype into its focused field and press Enter", EYES_NOTE)
        added = EYES_NOTE + "".join(eyes for _, eyes in M39_WORDS)
        for app in ("Mousepad", "mousepad", "xterm", "GTK", "Xfce", "Firefox"):
            self.assertNotIn(app, added)

    def test_a_cell_is_clicked_by_name_only_on_a_board(self):
        actions, error = parse_actions("THINK: move\nCLICK #3\nCLICK r4c4")
        self.assertIsNone(error)
        self.assertEqual([(a.verb, a.arg) for a in actions], [("LINE", ""), ("CELL", "r4c4")])
        self.assertEqual(actions[1].describe(), "CLICK r4c4")
        params = DesktopMixin._desk_params
        board = {"scene": 4, "grid": "8x8", "elements": [], "lines": []}
        self.assertEqual(params(actions[1], board), {"action": "click", "cell": "r4c4", "scene": 4})
        self.assertEqual(params(actions[1], {"scene": 4, "elements": [], "lines": []}),
                         {"action": "click", "text": "r4c4", "occurrence": 1}, "no board: text, as in M39")
        self.assertIn(GRID_NOTE, desk_prompt(board))
        self.assertNotIn(GRID_NOTE, desk_prompt({"scene": 4, "elements": []}))
        self.assertEqual(parse_actions('CLICK "r4c4"')[0][0].verb, "CLICK", "quoted is text")

    def test_done_lines_drop_numbers(self):
        self.assertEqual(done_line("CLICK x -> ok: #5 moved"), "CLICK x -> ok: 5 moved")
        self.assertEqual(len(done_line("x" * 300)), 120)


class SchemaTest(unittest.TestCase):
    def setUp(self):
        from aether.vm.component import VMComponent

        self.tmp = Path(tempfile.mkdtemp())
        self.guest = FakeGuest(self.tmp)
        self.vm = VMComponent(self.guest, open_apps=(), fresh_from=object(), on_demand=True,
                              reader=lambda png, w, h: [("Save", 0, 10, 40)])
        self.vm.push = lambda *a, **k: None
        self.vm.desk.sleep = lambda s: None

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_vm_desktop_takes_element_scene_and_names(self):
        self.guest.titles = ["apple-1.txt - Mousepad"]
        opened = self.vm.on_request("VM.Desktop", {"action": "open", "app": "mousepad", "file": "desk/apple-1.txt",
                                                   "names": 1})
        self.assertTrue(opened.ok, opened.message)
        click = self.vm.on_request("VM.Desktop", {"action": "click", "element": 1, "scene": 1})
        self.assertTrue(click.ok, click.message)
        self.assertEqual(click.value["error"], "NOT_ON_SCREEN")
        name = self.vm.on_request("VM.Desktop", {"action": "name", "element": 1, "scene": 1, "text": "save"})
        self.assertTrue(name.ok, name.message)
        for bad in ({"action": "click", "element": 61, "scene": 1}, {"action": "click", "element": 1, "scene": 0}):
            self.assertFalse(self.vm.on_request("VM.Desktop", bad).ok, bad)
        both = self.vm.on_request("VM.Desktop", {"action": "click", "element": 1, "scene": 1, "text": "Save"})
        self.assertEqual(both.code, "INVALID_PARAMS")
        self.assertLessEqual({op for op, _ in self.guest.ops}, DEPLOYED_OPS)


class AttachTest(unittest.TestCase):
    """The daemon gives the workshop desk its eyes, only there, and never stops for them."""

    def app(self, offered=True):
        class VM:
            def __init__(self):
                self.desk = Desk(reader)

            def desk_offered(self):
                return offered

        class App:
            vm = VM()
        return App()

    def test_attached_only_to_the_fresh_workshop_and_built_in_the_background(self):
        from unittest import mock

        from aether import daemon
        from aether.config import settings

        tmp = Path(tempfile.mkdtemp())
        try:
            with mock.patch.object(settings, "EYES", True), mock.patch.object(settings, "DATA_DIR", tmp), \
                    mock.patch.object(Eyes, "start") as start:
                app = self.app()
                daemon._attach_eyes(app)
                self.assertIsInstance(app.vm.desk.eyes, Eyes)
                start.assert_called_once()
                self.assertEqual(app.vm.desk.eyes.vocab.path, tmp / "mind" / "eyes.json")
                elsewhere = self.app(offered=False)
                daemon._attach_eyes(elsewhere)
                self.assertIsNone(elsewhere.vm.desk.eyes)
            with mock.patch.object(settings, "EYES", False):
                off = self.app()
                daemon._attach_eyes(off)
                self.assertIsNone(off.vm.desk.eyes)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_flag_is_read_by_the_daemon(self):
        import inspect

        from aether import daemon
        self.assertIn("_attach_eyes(app)", inspect.getsource(daemon.run))


class FlagTest(unittest.TestCase):
    def test_aether_eyes_is_read_as_every_other_flag(self):
        """12-13 (review): "off" or " 0" (a stray space in the plist) turned the eyes on."""
        import os
        import subprocess
        import sys

        code = ("import importlib, os, sys\nfrom aether.config import settings\nfor v in sys.argv[1:]:\n"
                "    os.environ['AETHER_EYES'] = v\n    print(importlib.reload(settings).EYES)\n"
                "os.environ.pop('AETHER_EYES')\nprint(importlib.reload(settings).EYES)")
        values = ["0", "off", " 0", "false", "no", "1", "yes", " TRUE "]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
        env.pop("AETHER_EYES", None)
        done = subprocess.run([sys.executable, "-c", code, *values], capture_output=True, text=True, env=env,
                              timeout=60)
        self.assertEqual(done.stdout.split(), ["False"] * 5 + ["True"] * 3 + ["True"], done.stderr)


# --------------------------------------------------------------------------- the live trial, replayed

class ReplayGuest:
    """The G16 guest of the live trial (12-14), replayed: its captures are the recorded live frames (a frame named
    by its png's bytes, its focus the capture's), its keys and typing move from frame to frame as they did there,
    and a pretend editor keeps the file's text, so the drive's checks read what was typed."""

    def __init__(self, frame: str, flow: dict, buffer: str = ""):
        from test_m40_scene import FOCUS as LIVE_FOCUS
        self.focus_of = LIVE_FOCUS
        self.frame, self.flow = frame, flow
        self.files: dict[str, str] = {}
        self.doc: str | None = None
        self.buffer, self.selected, self.dialog, self.name = buffer, False, False, ""
        self.ops: list[tuple[str, dict]] = []

    def move(self, op: str, key: str | None = None) -> None:
        self.frame = self.flow.get((self.frame, op, key), self.frame)

    def call(self, op, **params):
        self.ops.append((op, params))
        if op == "display.capture":
            return {"width": 1024, "height": 768, "frame": len(self.ops), "focus": self.focus_of[self.frame],
                    "pointer": [0, 0], "png": base64.b64encode(self.frame.encode()).decode()}
        if op == "fs.write":
            self.files[params["path"]] = base64.b64decode(params["data"]).decode()
        elif op == "fs.read":
            if params["path"] not in self.files:
                raise VMError("NOT_FOUND", params["path"])
            return {"data": base64.b64encode(self.files[params["path"]].encode()).decode()}
        elif op == "app.launch":
            self.doc = params.get("file")
            if self.doc:
                self.buffer = self.files.get(self.doc, "")
        elif op == "hid.type":
            if self.dialog:
                self.name += params["text"]
            else:
                self.buffer = params["text"] if self.selected else self.buffer + params["text"]
                self.selected = False
            self.move("type")
        elif op == "hid.key":
            key = params["key"]
            if key == "Ctrl+A":
                self.selected = True
            elif key == "Ctrl+S" and self.doc:
                self.files[self.doc] = self.buffer
            elif key == "Ctrl+S":
                self.dialog = True
            elif key == "Enter" and self.dialog:
                self.doc, self.dialog = self.name.removeprefix("/srv/world/"), False
                self.files[self.doc] = self.buffer
            elif key == "Enter":
                self.buffer += "\n"
            self.move("key", key)
        elif op == "hid.click":
            self.move("click")
        return {}


class LiveDesk(FakeDesk):
    """VM.Desktop as the component serves it: a real Desk with the real eyes over the recorded parses."""

    def __init__(self, guest: ReplayGuest):
        from test_m40_vocab import SessionKit
        super().__init__()
        self.guest = guest
        self.desk = Desk(reader, sleep=lambda s: None, eyes=Eyes(SessionKit(), Vocabulary(None)))

    def on_request(self, name, params):
        self.requests.append(dict(params))
        value = self.desk.serve(self.guest, params["action"], {k: v for k, v in params.items() if k != "action"})
        return Result.completed(source=self.name, value={**(value or {}), "boots": self.boots})


class TrialReplayTest(unittest.TestCase):
    """12-14 (live trial): levels 3 and 4 of the 9B's live trial on the G16, replayed through the drive, the desk
    and the eyes over the frames recorded there. In the trial she saw `#10 text "|hazel"`, typed the bars into the
    file and then invented five fruits; in the Save As dialog she saw `field "Name:" (focused, empty)` among 24
    things, clicked a `toggle "srv"`, folders and a sidebar place, and typed the name into a search box. The view
    she gets now is checked at each step, as she would read it."""

    WORDS = "hazel\ntimber\nnoble\nnectar\nyogurt\n"
    SORTED = "hazel\nnectar\nnoble\ntimber\nyogurt"
    # what the trial's tasks said (drives/desktop.py make_task)
    SORT = Task(3, "sort", "mousepad", "desk/words-577.txt", {"desk/words-577.txt": WORDS}, "desk/words-577.txt",
                "Mousepad is open on desk/words-577.txt, which holds 5 words, one per line. Replace its text with the "
                "same words in alphabetical order, one per line, then save it with Ctrl+S.", "把字照字母排好",
                SORTED)
    # from the trial's third step: the new document typed (the frames start there), the save as still to do
    SAVE_AS = Task(4, "save-as", "mousepad", None, {}, "desk/eagle-328.txt",
                   "Mousepad is open on the empty file desk/scratch-221.txt. Make a new document with Ctrl+N and type "
                   "these two lines into it:\ntimber walrus ivory\nkoala plume eagle\nThen save it with Ctrl+S: in the "
                   "save dialog, type the full name /srv/world/desk/eagle-328.txt and press Enter.",
                   "開新文件並另存成新檔", "timber walrus ivory\nkoala plume eagle")

    def session(self, task, guest, replies):
        import random
        from unittest import mock

        from aether.app.application import Application
        from aether.drives import desktop as desktop_module
        from aether.security import Budgets
        from test_m22 import Clock
        from test_m39_desktop import Typist

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "ws").mkdir()
        model = Typist()
        model.replies = list(replies)
        app = Application(model, workspace=tmp / "ws", data_dir=tmp / "data", body=None, vectors=False,
                          budgets=Budgets(()), perception=False, library=False)
        desk = LiveDesk(guest)
        app.core.register(desk)
        clock = Clock()
        drives = app.drives
        drives.tick_interval = 3600
        drives.clock = clock
        drives.rng = random.Random(5)
        drives.desktop_on = True
        drives.inner.update(last_user=clock.t, curiosity_at=clock.t, integrity_at=clock.t, awake_since=clock.t)
        drives.should_sleep = lambda away: False
        with mock.patch.object(desktop_module, "make_task", lambda rng, level: task):
            app.start()
            try:
                result = drives.use_the_computer()
            finally:
                app.stop()
        return result, [(p[0]["content"], p[1]["content"]) for p in model.prompts]

    @staticmethod
    def view(user: str) -> list[str]:
        return user.split("What is on the screen:\n", 1)[1].split("\n\n", 1)[0].splitlines()

    @staticmethod
    def done(user: str) -> list[str]:
        if "What you did so far:" not in user:
            return []
        return [d[2:] for d in user.split("What you did so far:\n", 1)[1].split("\n\n", 1)[0].splitlines()]

    def common(self, system: str, user: str) -> None:
        """What every step must give her: the keyboard-first prompt, no bars, no false facts of the trial."""
        self.assertIn("type into its focused field and press Enter", system)
        self.assertNotIn("clicks screen line n", system)
        self.assertNotIn("line by line, numbered", system)
        view = "\n".join(self.view(user))
        for wrong in ("|", "toggle", '"minimize"', '"gallery"', "region", "outside any window", "menu \"Name\""):
            self.assertNotIn(wrong, view)
        self.assertNotIn("Window title:", user, "the view's header names the window in front")
        self.assertTrue(self.view(user)[0].startswith("window ") and self.view(user)[0].endswith("(focused)"))

    def test_level_3_sort_five_words(self):
        flow = {("live-words", "key", "Ctrl+A"): "live-words-selected",
                ("live-words-selected", "type", None): "live-words-typed",
                ("live-words-typed", "key", "Ctrl+S"): "live-words-saved"}
        guest = ReplayGuest("live-words", flow)
        result, prompts = self.session(self.SORT, guest, [
            "THINK: select all to replace it\nKEY Ctrl+A",
            "THINK: type them sorted\nTYPE hazel\\nnectar\\nnoble\\ntimber\\nyogurt",
            "THINK: save\nKEY Ctrl+S"])
        self.assertTrue(result["good"], result)
        self.assertEqual(len(prompts), 3)
        for system, user in prompts:
            self.common(system, user)
        first, selected, typed = (self.view(user) for _, user in prompts)
        # the file's text, exact and in order, right after the text area that holds it
        self.assertEqual(first[0], 'window "/srv/world/desk/words-577.txt - Mousepad" (focused)')
        self.assertEqual([line.split(" ", 1)[1] for line in first[-6:]],
                         ["text area (caret not seen)"] + [f'text "{w}"' for w in self.WORDS.split()])
        self.assertIn("text area (all selected: typing replaces it)", "\n".join(selected))
        self.assertEqual(self.done(prompts[1][1]), ["KEY Ctrl+A -> ok: all text selected"])
        self.assertEqual([line.split(" ", 1)[1] for line in typed[-6:]],
                         [f'text "{w}"' for w in self.SORTED.split()[:4]]
                         + ['text area (typing goes here: last line, after "yogurt")', 'text "yogurt"'])
        said = self.done(prompts[2][1])[-1]
        self.assertTrue(said.startswith("TYPE 'hazel\\nnectar\\nnoble\\ntimber\\nyogurt' -> ok: text now: "
                                        '"hazel / nectar / noble / timber / yogurt"'), said)
        self.assertEqual(guest.files["desk/words-577.txt"], self.SORTED)
        # M39's text is all there: every word OCR read is in the view (but the window buttons, read "00x")
        self.every_word_is_shown(prompts, ("live-words", "live-words-selected", "live-words-typed"))

    def test_level_4_save_as(self):
        flow = {("live-new-typed", "key", "Ctrl+S"): "live-saveas",
                ("live-saveas", "type", None): "live-saveas-typed"}
        guest = ReplayGuest("live-new-typed", flow, buffer="timber walrus ivory\nkoala plume eagle")
        result, prompts = self.session(self.SAVE_AS, guest, [
            "THINK: save it\nKEY Ctrl+S",
            "THINK: the name field has the focus\nTYPE /srv/world/desk/eagle-328.txt",
            "THINK: done typing\nKEY Enter"])
        self.assertTrue(result["good"], result)
        self.assertEqual(len(prompts), 3)
        for system, user in prompts:
            self.common(system, user)
        editor, dialog, typed = (self.view(user) for _, user in prompts)
        self.assertIn('text area (typing goes here: last line, after "koala plume eagle")', "\n".join(editor))
        self.assertIn('text "timber walrus ivory"', "\n".join(editor))
        # the dialog opens with where her typing goes, first and said plainly
        self.assertEqual(dialog[:2], ['window "Save As" (focused)',
                                      '#1 field "Name:" (focused: typing goes here, empty)'])
        self.assertEqual(sum("typing goes here" in line for line in dialog), 1, "one place only")
        self.assertEqual(self.done(prompts[1][1]),
                         ['KEY Ctrl+S -> ok: new window "Save As": field "Name:" (focused, empty); buttons "Cancel", '
                          '"Save" (disabled)'])
        self.assertEqual(typed[1],
                         '#1 field "Name:" holding "/srv/world/desk/eagle-328.txt" (focused: typing goes here)')
        self.assertIn('#24 button "Save"', typed)
        said = self.done(prompts[2][1])[-1]   # a done line keeps 120 characters: where it went and what it holds fit
        self.assertTrue(said.startswith("TYPE '/srv/world/desk/eagle-328.txt' -> ok: typed into field \"Name:\", now "
                                        '"/srv/world/desk/eagle-328.txt"; "Save" no'), said)
        self.assertEqual(guest.files["desk/eagle-328.txt"], "timber walrus ivory\nkoala plume eagle")
        self.every_word_is_shown(prompts, ("live-new-typed", "live-saveas", "live-saveas-typed"))

    def every_word_is_shown(self, prompts, frames) -> None:
        """M39's lines lose nothing she needs: each word of them (what M39 showed her) is in the view, but for the
        window buttons OCR reads as "00x" and the title OCR misread (the view's header has the capture's)."""
        from aether.perception.eyes.change import _holds_typed
        from test_m40_scene import FOCUS as LIVE_FOCUS
        from test_m40_scene import raw

        alnum = lambda t: "".join(ch for ch in t.casefold() if ch.isalnum())  # noqa: E731
        for (_, user), name in zip(prompts, frames):
            shown = alnum("\n".join(self.view(user)))
            words = [w for text, *_ in build_scene(raw(name), LIVE_FOCUS[name]).lines for w in text.split()]
            lost = [w for w in words if alnum(w) and alnum(w) not in shown and alnum(w) not in ("00x", "0x")
                    and not _holds_typed(LIVE_FOCUS[name], alnum(w))]
            self.assertEqual(lost, [], name)
