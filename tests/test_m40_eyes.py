"""M40 (12-13): the real helper (eyes.swift) on the fixtures: compiled once, each fixture parsed once."""

from __future__ import annotations

import base64
import json
import math
import shutil
import struct
import tempfile
import time
import unittest
from pathlib import Path

from aether.perception.eyes.kit import VERSION, EyesKit
from aether.perception.eyes.rules import iou
from aether.perception.eyes.scene import build_scene

FIXTURES = Path(__file__).parent / "fixtures"
SCREENS = ("mousepad", "mousepad-file-menu", "mousepad-edit-menu", "mousepad-search-menu", "mousepad-new-tab",
           "mousepad-save-as", "mousepad-quit-dialog", "xterm",
           "mousepad-quit-top",   # 12-14 (field test): the quit dialog's top 320 px: the window behind it, inactive
           # 12-14 (live trial): the frames of the 9B's live trial on the G16
           "live-words", "live-words-selected", "live-words-typed", "live-words-saved", "live-new-typed",
           "live-saveas", "live-saveas-typed")
DRAWN = ("A", "A2", "B", "B2", "C", "D", "AW", "BW", "M", "F", "N", "G", "G2", "S", "T", "T2", "P3", "P3b",
         "P4", "P1", "OV", "OC", "OT", "DC1", "DC2", "TH", "CAL", "HUD", "SL", "P1b", "SEP", "LO", "CA", "TD")


def png_size(data: bytes) -> tuple[int, int]:
    return struct.unpack(">II", data[16:24])


def fixture(name: str) -> Path:
    return FIXTURES / ("screens" if name in SCREENS else "synthetic") / f"{name}.png"


@unittest.skipUnless(shutil.which("swiftc"), "needs swiftc (macOS)")
class HelperTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.kit = EyesKit(binary=cls.tmp / "aether-eyes")
        start = time.monotonic()
        cls.kit.ensure()
        cls.build = time.monotonic() - start
        cls.parsed, cls.seconds = {}, {}
        for name in SCREENS + DRAWN:
            start = time.monotonic()
            cls.parsed[name] = cls.kit.parse_file(fixture(name))
            cls.seconds[name] = time.monotonic() - start

    @classmethod
    def tearDownClass(cls):
        cls.kit.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_built_once_and_versioned(self):
        self.assertTrue(self.kit.ready())
        for name, raw in self.parsed.items():
            self.assertEqual((raw["v"], raw["w"] > 0), (VERSION, True), name)

    def test_a_fresh_parse_sees_what_was_recorded(self):
        """Element by element: kind, text, states and box. 12-13 (review): so every check of test_m40_scene on the
        recordings holds for the helper as it runs today (a macOS update, an eyes.swift edit not re-recorded).
        On a failure: re-run scripts/eyes_record.py and see that test_m40_scene still passes."""
        for name, raw in self.parsed.items():
            recorded = json.loads((FIXTURES / "eyes" / f"{name}.json").read_text())
            fresh, then = build_scene(raw).elements, build_scene(recorded).elements
            self.assertEqual(len(fresh), len(then), name)
            for a, b in zip(fresh, then):
                self.assertEqual((a.kind, a.text, a.state), (b.kind, b.text, b.state), name)
                self.assertGreaterEqual(iou(a.box, b.box), 0.8, f"{name}: {a.kind} {a.text!r}")
        moved = self.kit.diff(fixture("A").read_bytes(), fixture("A2").read_bytes())["diff"]["boxes"]
        then = json.loads((FIXTURES / "eyes" / "diffs.json").read_text())["A>A2"]["boxes"]
        self.assertEqual(len(moved), len(then))
        for a, b in zip(moved, then):
            self.assertGreaterEqual(iou(tuple(a[:4]), tuple(b[:4])), 0.8)

    def test_the_same_frame_differs_nowhere(self):
        data = fixture("mousepad").read_bytes()
        start = time.monotonic()
        diff = self.kit.diff(data, data)["diff"]
        self.assertLess(time.monotonic() - start, 0.3)
        self.assertEqual((diff["boxes"], diff["frac"]), ([], 0))
        moved = self.kit.diff(fixture("A").read_bytes(), fixture("A2").read_bytes())["diff"]
        self.assertEqual(len(moved["boxes"]), 2)

    def test_a_scroll_is_found_only_where_the_content_held(self):
        """12-13 (field test): the helper's own verdicts, fresh: the drawn list scrolled by two rows is found with
        its pane; a recolour, a dialog, a menu over text and a tab bar that pushed the text down are no scroll
        (Vision's registration had said "302 px" and "34 px")."""
        def diff(a, b):
            return self.kit.diff(fixture(a).read_bytes(), fixture(b).read_bytes())["diff"]

        d = diff("T", "T2")
        self.assertEqual((d["shift"], d["pane"]), ([0, 48], [40, 60, 273, 236]))
        self.assertGreaterEqual(d["held"], 0.7)
        for a, b in (("G", "G2"), ("mousepad-new-tab", "mousepad-save-as"), ("mousepad-save-as", "mousepad-new-tab"),
                     ("mousepad-search-menu", "mousepad-edit-menu"), ("mousepad-edit-menu", "mousepad"),
                     ("mousepad-new-tab", "mousepad"), ("mousepad", "mousepad-new-tab")):
            d = diff(a, b)
            self.assertEqual((d["shift"], d["pane"]), (None, None), f"{a}>{b}")
            self.assertLess(d["held"], 0.35, f"{a}>{b}")
        self.assertGreaterEqual(diff("G", "G2")["same"], 0.9, "a recolour keeps its edges")
        self.assertLess(diff("mousepad-new-tab", "mousepad-save-as")["same"], 0.1)

    def test_monospaced_cells_grow_and_a_dense_terminal_is_cut(self):
        """12-14 (review): a map with no message line above it is still cut into cells (the region grows over its
        rows). 12-14 (field test): a dense terminal's cells no longer fail past 160 shapes (its pictures are then
        matched exactly), so it is a region, waited for and read by its cells."""
        region = self.parsed["P1b"]["mono"][0]
        self.assertLess(region["y"], 60)
        self.assertGreaterEqual(len(region["rows"]), 7)
        self.assertFalse(region["dense"])
        dense = self.parsed["TD"]["mono"][0]
        self.assertTrue(dense["dense"])
        self.assertEqual((len(dense["rows"]), dense["p"]), (37, 9))
        self.assertGreater(len(dense["glyphs"]), 160)
        self.assertTrue(dense["lines"], "its second reading")

    def test_text_cells_carets_and_selected_words(self):
        """12-14 (live trial), fresh from the helper: no monospaced cell takes ink outside the text's own box (the
        window's frame beside an editor's lines, the light edge above selected text); a caret right after a letter,
        under the line above's descender, is a stroke whose neighbours stay inside its height; selected words' boxes
        start at their first letter, not past the letters that joined the highlight's edge."""
        for name in ("live-words", "live-new-typed"):   # the first cell, put back a pitch, holds the frame's column
            for region in self.parsed[name]["mono"]:
                self.assertLess(region["x0"], region["x"])
                self.assertFalse([row for row in region["rows"] if row["c"][0]], name)
        selected = self.parsed["live-words-selected"]["mono"][0]
        self.assertGreaterEqual(selected["rows"][0]["y"] + selected["lh"], selected["y"], "rows start at the text")
        glyphs = {g["id"]: g for g in selected["glyphs"]}
        self.assertFalse([g for g in glyphs.values() if g["b"][1] == 0 and g["b"][3] >= 15], "no edge in a cell")
        caret = [s for s in self.parsed["live-new-typed"]["strokes"] if s[0] == 331]
        self.assertEqual(len(caret), 1)
        x, y, w, h, top, low = caret[0]
        self.assertTrue(top > y and low < y + h - 1, caret)
        self.assertTrue([s for s in self.parsed["live-words-typed"]["strokes"] if s[0] == 243])
        starts = {wd["t"]: wd["x"] for line in self.parsed["live-words-selected"]["lines"] for wd in line["words"]}
        for word in ("hazel", "timber", "noble", "nectar", "yogurt"):
            self.assertLessEqual(starts[word], 197, word)

    def test_a_crop_is_128_on_its_long_side(self):
        crop = self.kit.crop(fixture("mousepad").read_bytes(), (784, 135, 12, 12))
        self.assertEqual(max(png_size(crop)), 128)

    def test_python_and_vision_agree_on_a_distance(self):
        """Scene C's two play buttons: the recorded prints' distance and Vision's computeDistance."""
        raw = self.parsed["C"]
        a, b = (next(c for c in raw["cands"] if (c["x"], c["y"]) == at) for at in ((8, 8), (8, 100)))
        mine = math.dist(*(struct.unpack("<768e", base64.b64decode(c["fp"])) for c in (a, b)))
        theirs = self.kit.dist(fixture("C"), (a["x"], a["y"], a["w"], a["h"]), (b["x"], b["y"], b["w"], b["h"]))["d"]
        self.assertLessEqual(abs(mine - theirs), 0.02)

    def test_a_print_asked_for_one_box_is_the_parses(self):
        """12-13 (review): ``print`` gives the same dHash and print as the parse for a candidate's box."""
        raw = self.parsed["mousepad-save-as"]
        cand = next(c for c in raw["cands"] if c["fp"])
        got = self.kit.print_box(fixture("mousepad-save-as").read_bytes(),
                                 (cand["x"], cand["y"], cand["w"], cand["h"]))
        self.assertEqual((got["dh"], got["v"]), (cand["dh"], VERSION))
        unpack = lambda fp: struct.unpack("<768e", base64.b64decode(fp))  # noqa: E731
        self.assertLessEqual(math.dist(unpack(got["fp"]), unpack(cand["fp"])), 0.01)

    def test_speed(self):
        for name, seconds in self.seconds.items():
            # 12-14 (field test): a dense terminal pays for its second reading (TD: ~1.25 s of OCR, then ~0.5 s)
            self.assertLess(seconds, 2.5 if name == "TD" else 1.5, name)
