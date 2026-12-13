"""M40 (12-13): her visual vocabulary - words for pictures, where they come from, and the budget for asking."""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether.perception.eyes import vocab as vocab_module
from aether.perception.eyes.eyes import Eyes
from aether.perception.eyes.render import render
from aether.perception.eyes.scene import build_scene
from aether.perception.eyes.vocab import Vocabulary, decode, encode, plain

FIXTURES = Path(__file__).parent / "fixtures"
DH = ["c040013030743000", "0001032323030101", "0001130705130101", "01454d71714d4501", "016159c9596c0401",
      "864040404c784074", "03014d6171790180", "010f3f6f63694180"]


def vec(angle: float, axis: int = 1) -> list[float]:
    """A unit vector at ``angle`` from the first axis: its distance from it is 2 sin(angle / 2)."""
    v = [0.0] * 768
    v[0], v[axis] = math.cos(angle), math.sin(angle)
    return v


def at(distance: float, axis: int = 1) -> str:
    return encode(vec(2 * math.asin(distance / 2), axis))


BASE = encode(vec(0.0))


class Days:
    def __init__(self, day="2026-12-13"):
        self.day = day

    def __call__(self):
        return self.day


class VocabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.days = Days()
        self.v = Vocabulary(self.tmp / "mind" / "eyes.json", today=self.days)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_float16_round_trip(self):
        values = [0.5, -0.25, 0.125] + [0.0] * 765
        self.assertEqual(list(decode(encode(values))), values)
        self.assertEqual(len(BASE), 2048)
        self.assertIsNone(decode("bm90IGEgcHJpbnQ="))

    def test_thresholds(self):
        self.v.learn("close", DH[1], BASE)
        self.assertEqual(self.v.match("", at(0.10)), ("close", ""))
        self.assertEqual(self.v.match("", at(0.25)), ("", "close"))
        self.assertIsNone(self.v.match("", at(0.5)))

    def test_an_exact_hash_needs_a_print_the_first_time(self):
        self.v.learn("close", DH[1], BASE)
        self.assertNotIn(DH[1], self.v.known_dhashes(), "not confirmed by a print yet")
        self.assertEqual(self.v.match(DH[1], at(0.05)), ("close", ""))
        self.assertIn(DH[1], self.v.known_dhashes())
        self.assertEqual(self.v.match(DH[1], None), ("close", ""), "then the hash alone is enough")

    def test_blank_hashes_say_nothing(self):
        self.assertTrue(plain("0000000000000000"))
        self.assertTrue(plain(DH[1], sd=1.0))
        self.assertFalse(plain(DH[1]))
        self.v.learn("blank", "0000000000000000", BASE)
        self.v.match("0000000000000000", BASE)
        self.assertEqual(self.v.known_dhashes(), [])
        self.v.saw("0000000000000000")
        self.assertEqual(self.v.seen, {})

    def test_precedence_told_label_vlm_did(self):
        self.v.learn_effect(DH[1], BASE, "close")
        self.assertEqual(self.v.match("", BASE), ("", "close"), "did is tentative")
        self.v.learn("shut", DH[1], BASE, source="vlm")
        self.assertEqual(self.v.match("", BASE), ("shut", ""))
        self.v.saw_label(DH[1], BASE, "Quit")
        self.assertEqual(self.v.match("", BASE), ("shut", ""), "a label does not replace a paid name")
        self.assertFalse(self.v.learn("bye", DH[1], BASE, source="did"))
        self.v.learn("exit", DH[1], BASE, source="told")
        self.assertEqual(self.v.match("", BASE), ("exit", ""))
        self.assertFalse(self.v.learn("nope", DH[1], BASE, source="vlm"))
        self.assertEqual(len(self.v.words), 1)

    def test_names_are_plain_words(self):
        self.assertFalse(self.v.learn("Close!", DH[1], BASE))
        self.assertFalse(self.v.learn("x" * 25, DH[1], BASE))
        self.assertTrue(self.v.learn("Close  Tab", DH[1], BASE))
        self.assertEqual(self.v.words[0]["name"], "close tab")

    def test_a_label_that_varies_names_nothing(self):
        self.v.saw_label(DH[0], BASE, "desk")
        self.assertEqual(self.v.match("", BASE), ("desk", ""))
        self.v.saw_label(DH[0], at(0.05), "games")
        self.assertIsNone(self.v.match("", BASE))
        self.assertTrue(self.v.words[0]["varies"])
        self.v.saw_label(DH[0], BASE, "desk")
        self.assertIsNone(self.v.match("", BASE), "once it varies, it stays unnamed")

    def test_an_effect_is_sure_the_second_time_and_cleared_by_another(self):
        self.v.learn_effect(DH[2], BASE, "close")
        self.assertEqual(self.v.stats()["tentative"], 1)
        self.v.learn_effect(DH[2], BASE, "close")
        self.assertEqual(self.v.match("", BASE), ("close", ""))
        self.v.learn_effect(DH[3], at(1.0, axis=2), "menu")
        self.v.learn_effect(DH[3], at(1.0, axis=2), "toggle")
        self.assertIsNone(self.v.match("", at(1.0, axis=2)), "a different effect clears it")

    def test_caps_evict_free_words_first(self):
        with mock.patch.object(vocab_module, "MAX_WORDS", 3):
            self.v.learn("paid", DH[0], at(1.0, 2), source="vlm")
            self.v.learn("told", DH[1], at(1.0, 3), source="told")
            self.v.saw_label(DH[2], at(1.0, 4), "label one")
            self.v.saw_label(DH[3], at(1.0, 5), "label two")
        self.assertEqual(sorted(w["name"] for w in self.v.words), ["label two", "paid", "told"])
        with mock.patch.object(vocab_module, "MAX_PRINTS", 2):
            self.v.learn("more", DH[4], at(1.0, 6), source="told")
        self.assertLessEqual(sum(len(w["prints"]) for w in self.v.words), 2)
        self.assertNotIn("label two", [w["name"] for w in self.v.words])

    def test_seen_counts_once_a_session_and_is_capped(self):
        self.v.saw(DH[1])
        self.v.saw(DH[1])
        self.assertEqual(self.v.seen[DH[1]], 1)
        self.assertFalse(self.v.worth_asking(DH[1]))
        self.v.new_session()
        self.v.saw(DH[1])
        self.assertTrue(self.v.worth_asking(DH[1]), "seen in two sessions")
        with mock.patch.object(vocab_module, "MAX_SEEN", 5):
            for i in range(20):
                self.v.saw(f"{0x0123456789abcdef + i * 977:016x}")
            self.v.save(force=True)
        self.assertLessEqual(len(json.loads(self.v.path.read_text())["seen"]), 5)

    def test_asked_waits_seven_days_or_one_after_a_failure(self):
        for _ in range(2):
            self.v.new_session()
            self.v.saw(DH[1])
            self.v.saw(DH[2])
        self.v.mark_asked(DH[1], ok=True)
        self.v.mark_asked(DH[2], ok=False)
        self.assertFalse(self.v.worth_asking(DH[1]))
        self.assertFalse(self.v.worth_asking(DH[2]))
        self.days.day = "2026-12-14"
        self.assertFalse(self.v.worth_asking(DH[1]))
        self.assertTrue(self.v.worth_asking(DH[2]))
        self.days.day = "2026-12-20"
        self.assertTrue(self.v.worth_asking(DH[1]))
        self.days.day = "2026-12-29"
        self.v.dirty = True
        self.v.save()
        self.assertEqual(self.v.asked, {}, "pruned past 7 days")

    def test_saved_atomically_and_read_back(self):
        self.v.learn("close", DH[1], BASE)
        self.v.match(DH[1], BASE)
        self.assertTrue(self.v.save())
        self.assertFalse(self.v.save(), "nothing changed, nothing written")
        self.assertEqual([p.name for p in self.v.path.parent.iterdir()], ["eyes.json"])
        data = json.loads(self.v.path.read_text())
        self.assertEqual((data["v"], data["rev"], data["recipe"]), (1, 1, {"pad": 4, "side": 64}))
        again = Vocabulary(self.v.path, today=self.days)
        self.assertEqual(again.match("", BASE), ("close", ""))

    def test_another_print_model_keeps_names_and_drops_prints(self):
        self.v.learn("close", DH[1], BASE)
        self.v.save()
        data = json.loads(self.v.path.read_text())
        data["rev"] = 99
        self.v.path.write_text(json.dumps(data))
        again = Vocabulary(self.v.path, today=self.days)
        self.assertEqual(again.words[0]["name"], "close")
        self.assertEqual(again.words[0]["prints"], [])

    def test_the_file_stays_small(self):
        for i in range(vocab_module.MAX_PRINTS // vocab_module.PRINTS_PER_WORD):
            self.v.learn(f"w{i}", f"{0x0123456789abcdef + i * 7919:016x}", at(1.0, 1 + i % 700))
        self.v.save()
        self.assertLess(self.v.path.stat().st_size, 2_000_000)


class FakeKit:
    def __init__(self):
        self.crops = 0

    def crop(self, png, box, pad=12, side=128):
        self.crops += 1
        return b"crop"

    def close(self):
        pass


class FakeNamer:
    def __init__(self, answer="close", up=True):
        self.answer, self.up, self.calls = answer, up, 0

    def available(self):
        return self.up

    def name(self, png):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class NamingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.days = Days()
        self.vocab = Vocabulary(self.tmp / "eyes.json", today=self.days)
        self.namer = FakeNamer()
        self.eyes = Eyes(FakeKit(), self.vocab, self.namer, per_day=2)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def want(self, *dhs):
        for dh in dhs:
            for _ in range(2):
                self.vocab.new_session()
                self.vocab.saw(dh)
            self.eyes._wanted[dh] = (b"png", (1, 2, 12, 12), at(1.0, 1 + DH.index(dh)), 40.0, "icon", (1, 2, 12, 12))

    def test_one_a_flush_within_the_days_budget(self):
        self.want(DH[1], DH[2], DH[3])
        self.assertEqual(self.eyes.flush_names(limit=1), 1)
        self.assertEqual(self.eyes.flush_names(limit=1), 1)
        self.assertEqual(self.eyes.flush_names(limit=1), 0, "two a day")
        self.assertEqual(self.namer.calls, 2)
        self.assertEqual(self.eyes.stats()["named_today"], 2)
        self.assertEqual(self.eyes.stats()["left"], 0)
        self.days.day = "2026-12-14"
        self.assertEqual(self.eyes.stats()["left"], 2, "a new day")
        self.assertEqual(self.eyes.flush_names(limit=1), 1)

    def test_a_failure_spends_and_waits_a_day(self):
        self.namer.answer = RuntimeError("the model is away")
        self.want(DH[1])
        self.assertEqual(self.eyes.flush_names(), 0)
        self.assertEqual(self.vocab.named_today, 1)
        self.assertEqual(self.vocab.asked[DH[1]], "2026-12-14")

    def test_an_answer_that_is_not_plain_words_is_dropped(self):
        from aether.perception.eyes.namer import clean_answer
        self.assertEqual(clean_answer("Close."), "close")
        self.assertEqual(clean_answer("search box"), "search box")
        self.assertIsNone(clean_answer("This is a small folder icon"))
        self.assertIsNone(clean_answer("<b>x</b>"))

    def test_no_sight_no_spending(self):
        self.namer.up = False
        self.want(DH[1])
        self.assertEqual(self.eyes.flush_names(), 0)
        self.assertEqual((self.namer.calls, self.vocab.named_today), (0, 0))

    def test_seen_once_is_not_asked(self):
        self.vocab.saw(DH[1])
        self.eyes._wanted[DH[1]] = (b"png", (1, 2, 12, 12), BASE, 40.0, "icon", (1, 2, 12, 12))
        self.assertEqual(self.eyes.flush_names(), 0)
        self.assertEqual(self.namer.calls, 0)

    def test_a_word_learned_on_one_row_names_its_twin_with_no_call(self):
        """Scene C: told that the first row's first button is "play", the second row's shows as play."""
        raw = json.loads((FIXTURES / "eyes" / "C.json").read_text())
        first = next(c for c in raw["cands"] if (c["x"], c["y"]) == (8, 8))
        self.vocab.learn("play", first["dh"], first["fp"], sd=first["sd"])
        view = render(build_scene(raw, vocab=self.vocab))
        self.assertEqual(sum("button icon play" in line for line in view.splitlines()), 2, view)
        self.assertEqual(self.namer.calls, 0)


class PrintKit:
    """A recorded parse, and a print for any box asked (eyes.swift ``print``)."""

    def __init__(self, name, fp):
        self.raw = json.loads((FIXTURES / "eyes" / f"{name}.json").read_text())
        self.fp, self.printed = fp, []

    def parse(self, png, prev=None, **kw):
        return self.raw

    def print_box(self, png, box):
        self.printed.append(tuple(box))
        return {"dh": "", "sd": 40.0, "fp": self.fp}

    def close(self):
        pass


class PrintlessTest(unittest.TestCase):
    """12-13 (review): the parse prints at most 16 pictures a frame; a word kept for one it did not print was never
    recognised, and a labelled one made a new word (and a file write) every frame."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.days = Days()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_naming_an_unprinted_picture_asks_its_print_and_it_is_known_again(self):
        kit = PrintKit("mousepad-save-as", at(1.0, 9))
        eyes = Eyes(kit, Vocabulary(None, today=self.days))
        _, scene, _ = eyes.see(b"png", 1024, 768, "Save As")
        el = next(e for e in scene.elements if e.dh == "010d286040680c05")
        self.assertIsNone(el.fp, "past the 16 prints")
        self.assertTrue(eyes.name(el, "back", b"png"))
        self.assertEqual(kit.printed, [el.extra["pbox"]])
        for _ in range(3):
            _, scene, _ = eyes.see(b"png", 1024, 768, "Save As")
            self.assertEqual(next(e for e in scene.elements if e.dh == el.dh).name, "back")

    def test_no_print_no_new_word(self):
        v = Vocabulary(None, today=self.days)
        self.assertFalse(v.learn("back", DH[1], None))
        v.learn_effect(DH[1], None, "close")
        v.saw_label(DH[1], None, "Home")
        self.assertEqual(v.words, [])

    def test_a_word_kept_without_a_print_is_found_by_its_hash_and_takes_one(self):
        v = Vocabulary(None, today=self.days)
        v.words = [{"name": "back", "tentative": False, "kind": "icon", "dh": [DH[1]], "prints": [],
                    "source": "told", "hits": 0, "since": "2026-12-13", "last": "2026-12-13", "varies": False}]
        v._prints = [[]]
        self.assertEqual(v.match(DH[1], None), ("back", ""))
        self.assertEqual(v.match(DH[1], BASE), ("back", ""))
        self.assertEqual(len(v.words[0]["prints"]), 1, "its first print kept")
        self.assertEqual(v.match("", at(0.05)), ("back", ""), "and now known by it")

    def test_a_labelled_icon_with_no_print_does_not_fill_the_file(self):
        data = json.loads((FIXTURES / "eyes" / "mousepad-save-as.json").read_text())
        home = next(c for c in data["cands"] if c["dh"] == "c040013030743000")
        home["fp"] = None
        v = Vocabulary(self.tmp / "eyes.json", today=self.days)
        writes = []
        for _ in range(10):
            build_scene(data, vocab=v)
            writes.append(v.save())
        self.assertEqual(len(v.words), 3, "desk, world, games; no word for Home without its print")
        self.assertLessEqual(sum(writes), 1)


class SameTwiceTest(unittest.TestCase):
    def test_a_picture_named_under_another_hash_is_not_paid_for_again(self):
        vocab = Vocabulary(None, today=Days())
        namer = FakeNamer()
        eyes = Eyes(FakeKit(), vocab, namer, per_day=5)
        vocab.learn("folder", DH[1], BASE, source="vlm")
        for _ in range(2):
            vocab.new_session()
            vocab.saw(DH[2])
        eyes._wanted[DH[2]] = (b"png", (1, 2, 12, 12), at(0.1), 40.0, "icon", (1, 2, 12, 12))
        self.assertEqual(eyes.flush_names(), 0)
        self.assertEqual((namer.calls, vocab.named_today), (0, 0))

    def test_no_print_to_be_had_no_call(self):
        vocab = Vocabulary(None, today=Days())
        namer = FakeNamer()
        eyes = Eyes(FakeKit(), vocab, namer, per_day=5)   # FakeKit has no print verb
        for _ in range(2):
            vocab.new_session()
            vocab.saw(DH[3])
        eyes._wanted[DH[3]] = (b"png", (1, 2, 12, 12), None, 40.0, "icon", (1, 2, 12, 12))
        self.assertEqual(eyes.flush_names(), 0)
        self.assertEqual((namer.calls, vocab.named_today), (0, 0))
