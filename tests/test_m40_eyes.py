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
from collections import Counter
from pathlib import Path

from aether.perception.eyes.kit import VERSION, EyesKit
from aether.perception.eyes.scene import build_scene

FIXTURES = Path(__file__).parent / "fixtures"
SCREENS = ("mousepad", "mousepad-file-menu", "mousepad-edit-menu", "mousepad-search-menu", "mousepad-new-tab",
           "mousepad-save-as", "mousepad-quit-dialog", "xterm")
DRAWN = ("A", "A2", "B", "B2", "C", "D")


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
        for name, raw in self.parsed.items():
            recorded = json.loads((FIXTURES / "eyes" / f"{name}.json").read_text())
            fresh = Counter(e.kind for e in build_scene(raw).elements)
            then = Counter(e.kind for e in build_scene(recorded).elements)
            self.assertEqual(fresh, then, name)

    def test_the_same_frame_differs_nowhere(self):
        data = fixture("mousepad").read_bytes()
        start = time.monotonic()
        diff = self.kit.diff(data, data)["diff"]
        self.assertLess(time.monotonic() - start, 0.3)
        self.assertEqual((diff["boxes"], diff["frac"]), ([], 0))
        moved = self.kit.diff(fixture("A").read_bytes(), fixture("A2").read_bytes())["diff"]
        self.assertEqual(len(moved["boxes"]), 2)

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

    def test_speed(self):
        for name, seconds in self.seconds.items():
            self.assertLess(seconds, 1.5, name)
