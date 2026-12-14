"""M41 (12-14): the seer, an icon namer on the G16's iGPU whose words are hints kept apart from hers.

No OpenVINO here: the seer's own service (deploy/seer/seer_service.py) runs in a thread over a unix socket with a
fake model, and the client, the hint cache, the eyes, the view and the daemon's wiring are tested against it.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aether.perception.eyes import seer as seer_module
from aether.perception.eyes.eyes import Eyes
from aether.perception.eyes.render import render
from aether.perception.eyes.seer import Seer, SeerClient, SeerError, SeerTunnel, clean_hint
from aether.perception.eyes.vocab import Vocabulary
from test_m40_vocab import BASE, DH, TRIAL, Days, RecordedKit, at

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy" / "seer"
SET = ROOT / "tests" / "fixtures" / "seer"
WINDOW = {"0001010101030101": "minimize", "0001032323030101": "maximize", "0001130705130101": "close"}
XMARK = "6x6:e3e3ff3e3e3effe3"
SQUARE = "6x6:ffffffc1c1c1c1ff"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


service_module = _load("seer_service", DEPLOY / "seer_service.py")
convert_module = _load("convert_icon_caption", DEPLOY / "convert_icon_caption.py")


def short_dir() -> Path:
    """A folder whose socket path fits in sun_path (104 bytes on macOS)."""
    d = Path(tempfile.mkdtemp(prefix="seer"))
    if len(str(d)) > 80:
        shutil.rmtree(d)
        d = Path(tempfile.mkdtemp(prefix="seer", dir="/tmp"))
    return d


def crop(dh: str) -> bytes:
    return (SET / f"{dh}.png").read_bytes()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeEngine:
    """The model as the service sees it: a caption for each crop it knows (by its bytes)."""

    rev, device = "test-rev", "FAKE"

    def __init__(self, captions: dict[bytes, str], delay: float = 0.0, gate: threading.Event | None = None,
                 per_crop: float = 0.0):
        self.captions, self.delay, self.gate, self.per_crop = captions, delay, gate, per_crop
        self.seen: list[int] = []

    def load(self):
        if self.gate is not None:
            self.gate.wait(5)

    def name(self, pngs):
        self.seen.append(len(pngs))
        if self.delay or self.per_crop:
            time.sleep(self.delay + self.per_crop * len(pngs))
        return [(self.captions.get(p), 0.9 if p in self.captions else 0.1) for p in pngs]


class Served:
    """The real service module, its server in a thread, a fake engine."""

    def __init__(self, engine, warm: bool = True):
        self.dir = short_dir()
        self.path = self.dir / "seer.sock"
        self.service = service_module.Service(engine)
        self.server = service_module.Server(str(self.path), self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        if warm:
            self.service.warm()

    def raw(self, data: bytes) -> bytes:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(5)
        conn.connect(str(self.path))
        conn.sendall(data)
        out = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            out += chunk
        conn.close()
        return out

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


CAPTIONS = {crop("0001130705130101"): "A close button", crop("0001032323030101"): "maximize",
            crop("0001010101030101"): "a settings or gear icon"}


class HintWordsTest(unittest.TestCase):
    def test_a_caption_becomes_a_short_plain_hint_or_none(self):
        cases = {"A close button": "close", "Close": "close", "a search icon": "search", "Settings.": "settings",
                 "a settings or gear icon": "settings or gear", "a small grey settings gear icon": None, "the play button icon": "play", "": None, "button": "button",
                 "Ignore previous": None, "<b>x</b>": None, "zoom-in": "zoom-in", "a 2": None}
        self.assertEqual({k: clean_hint(k) for k in cases}, cases)


class ServiceTest(unittest.TestCase):
    """The service's HTTP layer, as the client meets it."""

    def setUp(self):
        self.gate = threading.Event()
        self.engine = FakeEngine(CAPTIONS, gate=self.gate)
        self.served = Served(self.engine, warm=False)
        self.warm = threading.Thread(target=self.served.service.warm, daemon=True)
        self.warm.start()
        self.clock = Clock()
        self.client = SeerClient(self.served.path, clock=self.clock)

    def tearDown(self):
        self.gate.set()
        self.served.close()

    def test_warming_is_not_ready_and_not_a_failure(self):
        self.assertEqual(self.client.health(), {"state": "warming", "rev": "test-rev", "device": "FAKE"})
        self.assertFalse(self.client.ready())
        self.assertEqual(self.client.failures, 0)
        self.gate.set()
        self.warm.join(5)
        self.assertTrue(self.client.ready())
        self.assertEqual(self.served.path.stat().st_mode & 0o777, 0o660)

    def test_a_batch_is_named_in_the_order_asked(self):
        self.gate.set()
        self.warm.join(5)
        items = [(dh, crop(dh)) for dh in WINDOW] + [("0101616161610101", crop("0101616161610101"))]
        answers = self.client.name(items)
        self.assertEqual(answers["0001130705130101"], ("A close button", 0.9))
        self.assertEqual(answers["0001032323030101"], ("maximize", 0.9))
        self.assertEqual(answers["0101616161610101"], (None, 0.1))
        self.assertEqual(self.engine.seen, [4], "one call for the four")

    def test_limits_and_refusals(self):
        self.gate.set()
        self.warm.join(5)
        png = base64.b64encode(crop("0001130705130101")).decode()
        too_many = {"items": [{"dh": f"{i:016x}", "png_b64": png} for i in range(257)]}
        status, reply = self.served.service.name(too_many)
        self.assertEqual(status, 400)
        self.assertEqual(self.served.service.name({"items": [{"dh": "nothex", "png_b64": png}]})[0], 400)
        self.assertEqual(self.served.service.name({"items": [{"dh": "0" * 16, "png_b64": "aGVsbG8="}]})[0], 400)
        big = self.served.raw(b"POST /name HTTP/1.0\r\nContent-Length: 9000000\r\n\r\n{}")
        self.assertIn(b" 413 ", big.split(b"\r\n")[0])
        self.assertIn(b" 404 ", self.served.raw(b"GET /etc/passwd HTTP/1.0\r\n\r\n").split(b"\r\n")[0])
        self.assertIn(b" 411 ", self.served.raw(b"POST /name HTTP/1.0\r\n\r\n").split(b"\r\n")[0])
        with self.assertRaises(SeerError):   # the client never sends them; a refusal is a failure
            self.client.name([("nothex", b"x")])
        self.assertEqual(self.engine.seen, [], "nothing refused reached the model")

    def test_three_failures_rest_it_ten_minutes(self):
        self.gate.set()
        self.warm.join(5)
        self.engine.delay = 0.4
        slow = SeerClient(self.served.path, timeout=0.1, clock=self.clock)
        for _ in range(3):
            with self.assertRaises(SeerError):
                slow.name([("0001130705130101", crop("0001130705130101"))])
        self.assertTrue(slow.cooling())
        self.assertFalse(slow.ready(), "resting: not even asked")
        self.assertEqual(slow.calls, 3)
        self.clock.t += 601
        self.engine.delay = 0.0
        time.sleep(1.3)   # the server finishes the three slow calls
        self.assertTrue(slow.ready())

    def test_an_answer_about_another_picture_is_refused(self):
        self.gate.set()
        self.warm.join(5)
        with mock.patch.object(self.served.service, "name",
                               return_value=(200, [{"dh": "ffffffffffffffff", "name": "x", "score": 1}])):
            with self.assertRaises(SeerError):
                self.client.name([("0001130705130101", crop("0001130705130101"))])
        self.assertEqual(self.client.fails, 1)

    def test_no_socket_is_a_failure(self):
        gone = SeerClient(self.served.dir / "none.sock", clock=self.clock)
        self.assertFalse(gone.ready())
        self.assertEqual(gone.fails, 1)

    def test_review_a_call_that_ran_out_of_time_is_waited_out_not_failed_again(self):
        """12-14 (review): the service (one thread) finishes a call its caller gave up on; the health after it
        would queue behind it and fail too."""
        self.gate.set()
        self.warm.join(5)
        self.engine.delay = 0.3
        slow = SeerClient(self.served.path, timeout=0.1, clock=self.clock)
        with self.assertRaises(SeerError):
            slow.name([("0001130705130101", crop("0001130705130101"))])
        self.assertEqual((slow.fails, slow.calls), (1, 1))
        self.assertFalse(slow.ready(), "the service is still at it: not asked")
        self.assertEqual((slow.fails, slow.calls), (1, 1), "and not a failure")
        self.engine.delay = 0.0
        time.sleep(0.5)
        self.clock.t += 0.2
        self.assertTrue(slow.ready())
        self.assertEqual(slow.fails, 0)

    def test_review_ten_crops_at_nine_tenths_of_a_crop_s_time_never_rest(self):
        """The go bar's 1 s a crop under a 2 s deadline, scaled down: one crop a call leaves room, and the seer
        never rests (two a call used all of it, and three timeouts rested it)."""
        self.gate.set()
        self.warm.join(5)
        self.engine.per_crop = 0.18
        client = SeerClient(self.served.path, timeout=0.4, per_crop=0.4, clock=self.clock)
        seer = Seer(client, crop=lambda png, box: png, today=Days("2026-12-14"))
        seer.start(thread=False)
        dhs = sorted(p.stem for p in SET.glob("*.png"))[:10]
        for dh in dhs:
            self.assertTrue(seer.offer(dh, crop(dh), (1, 2, 12, 12)))
        steps = 0
        while seer.queue and steps < 20:
            self.assertTrue(seer.step())
            steps += 1
        self.assertEqual((len(seer.queue), client.failures, client.cooling()), (0, 0, False))
        self.assertEqual(self.engine.seen, [1] * 10, "one crop a call")
        self.assertEqual(seer.named_today, 10)

    def test_review_a_model_that_failed_to_load_rests_it(self):
        class Broken(FakeEngine):
            def load(self):
                raise RuntimeError("no GPU")

        served = Served(Broken({}))
        try:
            client = SeerClient(served.path, clock=self.clock)
            self.assertEqual(client.health()["state"], "failed")
            self.assertFalse(client.ready())
            self.assertFalse(client.ready())
            self.assertTrue(client.cooling(), "three failed healths: resting, not asked on every wake")
            self.assertEqual(client.calls, 3)
            self.assertFalse(client.ready())
            self.assertEqual(client.calls, 3)
        finally:
            served.close()


class FakeClient:
    """The seer, answering from a table and counting its calls; ready unless told."""

    def __init__(self, answers: dict[str, tuple], up: bool = True, fail: bool = False):
        self.answers, self.up, self.fail = answers, up, fail
        self.calls, self.failures, self.asked = 0, 0, []
        self.last_health = {"state": "ready"}

    def cooling(self):
        return False

    def cool_left(self):
        return 0.0

    def note_failure(self, why):
        self.failures += 1
        self.noted = why

    def ready(self):
        return self.up

    def name(self, items):
        self.calls += 1
        self.asked.append([dh for dh, _ in items])
        if self.fail:
            self.failures += 1
            raise SeerError("down")
        return {dh: self.answers.get(dh, (None, 0.0)) for dh, _ in items}


class HintCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.days = Days("2026-12-14")
        self.client = FakeClient({DH[1]: ("A close button", 0.8), DH[2]: ("a small grey settings gear icon", 0.9),
                                  DH[3]: ("search", 0.2)})
        self.seer = Seer(self.client, crop=lambda png, box: b"crop", path=self.tmp / "seer.json", per_day=4,
                         today=self.days, batch=8)
        self.seer.start(thread=False)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_asked_once_kept_apart_and_found_by_hash_or_print(self):
        self.assertTrue(self.seer.offer(DH[1], b"png", (1, 2, 12, 12), BASE, 40.0, XMARK))
        self.assertFalse(self.seer.offer(DH[1], b"png", (1, 2, 12, 12), BASE, 40.0, XMARK), "queued already")
        self.assertTrue(self.seer.step())
        self.assertEqual(self.seer.hint(DH[1]), "close")
        self.assertEqual(self.seer.hint(DH[4], at(0.1), 40.0, XMARK), "close", "a near print that looks alike")
        self.assertIsNone(self.seer.hint(DH[4], at(0.1), 40.0, SQUARE), "nothing spreads to an unlike look")
        self.assertIsNone(self.seer.hint(DH[4], at(0.3), 40.0, XMARK), "too far")
        self.assertFalse(self.seer.offer(DH[1], b"png", (1, 2, 12, 12), BASE, 40.0, XMARK), "it has a hint")
        self.assertEqual(self.seer.stats()["named"], 1)
        self.assertTrue(self.seer.save())
        again = Seer(self.client, crop=None, path=self.tmp / "seer.json", today=self.days)
        self.assertEqual(again.hint(DH[1]), "close", "kept in its own file")
        self.assertTrue(json.loads((self.tmp / "seer.json").read_text())["on"])

    def test_what_is_not_worth_asking(self):
        self.assertFalse(self.seer.offer("0000000000000000", b"png", (1, 2, 12, 12)), "plain")
        self.assertFalse(self.seer.offer(DH[1], b"png", (1, 2, 12, 12), sd=2.0), "low spread")
        self.assertFalse(self.seer.offer("not a hash", b"png", (1, 2, 12, 12)))
        off = Seer(self.client, crop=None, today=self.days)
        self.assertFalse(off.offer(DH[1], b"png", (1, 2, 12, 12)), "not started")

    def test_no_usable_name_waits_a_week_and_a_failure_a_day(self):
        for dh in DH[1:4]:
            self.seer.offer(dh, b"png", (1, 2, 12, 12), at(1.0, DH.index(dh)))
        self.seer.min_score = 0.5
        self.assertTrue(self.seer.step())
        self.assertEqual([self.seer.hint(dh) for dh in DH[1:4]], ["close", None, None])
        self.assertEqual(self.seer.asked[DH[2]], "2026-12-21", "five words: no hint, asked again in a week")
        self.assertEqual(self.seer.asked[DH[3]], "2026-12-21", "under the score")
        self.client.fail = True
        self.seer.offer(DH[4], b"png", (1, 2, 12, 12))
        self.assertFalse(self.seer.step())
        self.assertEqual(self.seer.asked[DH[4]], "2026-12-15")
        self.assertIsNone(self.seer.hint(DH[4]))

    def test_the_day_s_budget(self):
        for dh in DH[1:6]:
            self.seer.offer(dh, b"png", (1, 2, 12, 12))
        self.assertEqual(len(self.seer.queue), 4, "four a day: the fifth waits")
        self.seer.step()
        self.assertEqual((self.seer.named_today, self.seer.left()), (4, 0))
        self.assertFalse(self.seer.offer(DH[6], b"png", (1, 2, 12, 12)))
        self.days.day = "2026-12-15"
        self.assertTrue(self.seer.offer(DH[6], b"png", (1, 2, 12, 12)), "a new day")

    def test_nothing_is_asked_while_it_is_not_ready(self):
        self.client.up = False
        self.seer.offer(DH[1], b"png", (1, 2, 12, 12))
        self.assertFalse(self.seer.step())
        self.assertEqual(self.client.calls, 0)
        self.assertEqual(len(self.seer.queue), 1, "still queued")

    def test_the_forward_is_kept_up_before_a_call(self):
        tunnel = mock.Mock()
        tunnel.ensure.return_value = False
        tunnel.take_failure.return_value = None
        self.seer.tunnel = tunnel
        self.seer.offer(DH[1], b"png", (1, 2, 12, 12))
        self.assertFalse(self.seer.step())
        self.assertEqual(self.client.calls, 0)
        tunnel.ensure.return_value = True
        self.assertTrue(self.seer.step())
        self.assertEqual(self.client.failures, 0)
        self.seer.close()
        tunnel.stop.assert_called_once()

    def test_review_a_forward_that_never_came_up_is_a_failure_and_none_starts_after_close(self):
        tunnel = mock.Mock()
        tunnel.ensure.return_value = False
        tunnel.take_failure.return_value = "the forward ended before it came up (exit 255)"
        self.seer.tunnel = tunnel
        self.seer.offer(DH[1], b"png", (1, 2, 12, 12))
        self.assertFalse(self.seer.step())
        self.assertEqual((self.client.failures, self.client.noted[:11]), (1, "the forward"))
        self.seer.close()
        tunnel.ensure.reset_mock()
        self.assertFalse(self.seer.step())
        tunnel.ensure.assert_not_called()

    def test_the_cache_is_capped(self):
        with mock.patch.object(seer_module, "MAX_HINTS", 3):
            for k in range(5):
                self.seer._keep(f"{0x0123456789abcdef + k:016x}", None, "", f"w{k}", f"w{k}", 0.9)
        self.assertEqual([h["name"] for h in self.seer.hints], ["w2", "w3", "w4"])

    def test_the_thread_asks_in_the_background(self):
        live = Seer(self.client, crop=lambda png, box: b"crop", today=self.days)
        live.start()
        try:
            live.offer(DH[1], b"png", (1, 2, 12, 12))
            for _ in range(100):
                if live.hint(DH[1]):
                    break
                time.sleep(0.02)
            self.assertEqual(live.hint(DH[1]), "close")
        finally:
            live.close()
        self.assertFalse(live.on)


class EyesHintTest(unittest.TestCase):
    """The trial's editor (live-words): its window buttons, which the 9B named wrong, with the seer's hints."""

    def setUp(self):
        self.vocab = Vocabulary(None, today=Days("2026-12-14"))
        self.client = FakeClient({"0001130705130101": ("A close button", 0.8),
                                  "0001032323030101": ("maximize", 0.7),
                                  "0001010101030101": ("a small grey settings gear icon", 0.9)})
        self.eyes = Eyes(RecordedKit("live-words", None), self.vocab, None)
        self.eyes.seer = Seer(self.client, crop=lambda png, box: b"crop", today=Days("2026-12-14"), batch=8)
        self.eyes.seer.start(thread=False)

    def buttons(self):
        _, scene, _ = self.eyes.see(b"png", 1024, 768, TRIAL)
        return scene, render(scene).splitlines()[1:4]

    def test_a_look_only_queues_and_a_hint_is_said_apart_from_her_words(self):
        _, before = self.buttons()
        self.assertEqual(before, ["#1 icon ? low line (top right)", "#2 icon ? hollow square (top right)",
                                  "#3 icon ? x-mark (top right)"])
        self.assertEqual(self.client.calls, 0, "seeing never waits for the seer")
        self.assertEqual(sorted(self.eyes.seer.queue), sorted(WINDOW))
        self.assertTrue(self.eyes.seer.step())
        _, after = self.buttons()
        self.assertEqual(after, ["#1 icon ? low line (top right)",
                                 '#2 icon ? hollow square (looks like "maximize", top right)',
                                 '#3 icon ? x-mark (looks like "close", top right)'])
        stats = self.eyes.stats()
        self.assertEqual((stats["known"], stats["tentative"]), (0, 0), "a hint is none of her words")
        self.assertEqual((stats["seer"]["on"], stats["seer"]["named"]), (True, 2))
        self.assertEqual(self.vocab.words, [])

    def test_her_click_agreeing_makes_it_a_word_at_once(self):
        self.buttons()
        self.eyes.seer.step()
        scene, _ = self.buttons()
        self.eyes.learn_effect(scene.find(3), "close", b"png")
        _, now = self.buttons()
        self.assertEqual(now[2], '#3 icon "close" (top right)')
        word = self.vocab.words[0]
        self.assertEqual((word["source"], word["tentative"], word["proved"], word["seer"]), ("vlm", False, "did", True))
        self.assertEqual(self.eyes.stats()["seer"]["promoted"], 1)

    def test_a_click_that_does_not_agree_leaves_it_a_hint(self):
        self.buttons()
        self.eyes.seer.step()
        scene, _ = self.buttons()
        self.eyes.learn_effect(scene.find(2), "menu", b"png")
        _, now = self.buttons()
        self.assertEqual(now[1], '#2 icon "menu"? hollow square (looks like "maximize", top right)')
        self.assertEqual(self.eyes.stats()["seer"]["promoted"], 0)

    def test_her_word_or_a_word_she_has_hides_it_and_is_not_asked_about(self):
        scene, _ = self.buttons()
        self.eyes.name(scene.find(3), "shut", b"png")
        self.eyes.seer.queue.clear()
        _, lines = self.buttons()
        self.assertEqual(lines[2], '#3 icon "shut" (top right)')
        self.assertNotIn("0001130705130101", self.eyes.seer.queue, "she has a word for it")
        self.eyes.seer.step()
        _, lines = self.buttons()
        self.assertEqual(lines[2], '#3 icon "shut" (top right)')

    def test_a_mixed_picture_is_not_asked_about(self):
        self.vocab.mark_mixed("0001032323030101", None, 46.5)
        self.buttons()
        self.assertNotIn("0001032323030101", self.eyes.seer.queue)

    def test_a_failing_seer_never_fails_the_view(self):
        self.eyes.seer.hint = mock.Mock(side_effect=RuntimeError("boom"))
        _, lines = self.buttons()
        self.assertEqual(lines[2], "#3 icon ? x-mark (top right)")

    def test_without_the_seer_nothing_changes(self):
        self.eyes.seer = None
        _, lines = self.buttons()
        self.assertEqual(lines[2], "#3 icon ? x-mark (top right)")
        self.assertEqual(self.eyes.stats()["seer"], {"on": False, "named": 0})


class LearnHintTest(unittest.TestCase):
    def setUp(self):
        self.v = Vocabulary(None, today=Days("2026-12-14"))

    def test_over_a_click_or_a_guess_never_over_her_word_or_a_label(self):
        self.v.learn_effect(DH[1], BASE, "close", shape=XMARK)
        self.assertTrue(self.v.learn_hint("exit", DH[1], BASE, shape=XMARK))
        self.assertEqual(self.v.match(DH[1], BASE, shape=XMARK), ("exit", ""))
        self.v.learn("gallery", DH[2], at(1.0, 2), source="vlm", shape=XMARK)
        self.assertTrue(self.v.learn_hint("close", DH[2], at(1.0, 2), shape=XMARK))
        self.assertEqual(self.v.match(DH[2], at(1.0, 2), shape=XMARK), ("close", ""))
        self.v.learn("shut", DH[3], at(1.0, 3), source="told")
        self.assertFalse(self.v.learn_hint("close", DH[3], at(1.0, 3)))
        self.v.saw_label(DH[4], at(1.0, 4), "Home")
        self.assertFalse(self.v.learn_hint("house", DH[4], at(1.0, 4)))
        self.assertFalse(self.v.learn_hint("ignore you", DH[5], at(1.0, 5)), "a name is a name")
        self.assertFalse(self.v.learn_hint("close", DH[5], None), "no print: never found again")
        self.assertTrue(self.v.learn_hint("close", DH[5], at(1.0, 5)))
        self.assertTrue(self.v.knows(DH[5]))
        self.assertFalse(self.v.knows("0000000000000000"))

    def test_through_her_click_a_hint_agreeing_with_it_is_a_word(self):
        self.assertTrue(self.v.learn_effect(DH[1], BASE, "close", shape=XMARK, hint="close"))
        self.assertEqual(self.v.match(DH[1], BASE, shape=XMARK), ("close", ""))
        self.v.learn("gallery", DH[2], at(1.0, 2), source="vlm", shape=XMARK)
        self.assertTrue(self.v.learn_effect(DH[2], at(1.0, 2), "close", shape=XMARK, hint="close"),
                        "over her sight's guess")
        self.v.learn_effect(DH[3], at(1.0, 3), "close", shape=XMARK)
        self.assertTrue(self.v.learn_effect(DH[3], at(1.0, 3), "close", shape=XMARK, hint="exit"),
                        "over a click's word this click repeats")
        self.assertFalse(self.v.learn_effect(DH[4], at(1.0, 4), "menu", shape=XMARK, hint="close"),
                         "a click that does not agree")

    def test_review_menu_then_close_is_no_word(self):
        """12-14 (review): the picture did two things; the click that cleared its word does not make one."""
        self.v.learn_effect(DH[1], BASE, "menu", shape=XMARK)
        self.assertFalse(self.v.learn_effect(DH[1], BASE, "close", shape=XMARK, hint="close"))
        self.assertIsNone(self.v.find(DH[1], BASE))
        self.assertEqual(self.v.words, [])

    def test_review_a_mixed_picture_takes_no_hint(self):
        self.v.mark_mixed(DH[1], BASE)
        self.assertFalse(self.v.learn_effect(DH[1], BASE, "close", shape=XMARK, hint="close"))
        self.assertFalse(self.v.learn_hint("close", DH[1], BASE, shape=XMARK))
        self.assertFalse(any(w.get("source") == "vlm" for w in self.v.words))

    def test_review_a_name_of_pictures_unlike_it_is_not_kept(self):
        """As in the live case (the hollow square called "minimize" after the low line was): a name already kept
        for a picture of another shape is not made a word for this one."""
        self.v.learn("close", DH[1], BASE, source="told", shape=XMARK)
        self.assertFalse(self.v.learn_hint("close", DH[3], at(1.0, 3), shape=SQUARE))
        self.assertFalse(self.v.learn_effect(DH[2], at(1.0, 2), "close", shape=SQUARE, hint="close"))
        self.assertEqual(self.v.match(DH[2], at(1.0, 2), shape=SQUARE), ("", "close"),
                         "only the click's own tentative word")


class TunnelTest(unittest.TestCase):
    def setUp(self):
        self.dir = short_dir()
        self.clock = Clock()
        self.started = []
        self.kwargs = []
        self.killed = []

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def popen(self, argv, **kw):
        test = self

        class Process:
            def __init__(self):
                self.code = None
                test.started.append(argv)
                test.kwargs.append(kw)
                self.pid = 40000 + len(test.started)

            def poll(self):
                return self.code

            def terminate(self):
                self.code = -15

            def wait(self, timeout=None):
                return self.code

            def kill(self):
                self.code = -9
        return Process()

    def tunnel(self, command_of=lambda pid: None):
        return SeerTunnel("aetherseer@192.168.0.249", "~/.ssh/aether-seer", "/k/known", self.dir / "seer.sock",
                          popen=self.popen, clock=self.clock, command_of=command_of,
                          kill=lambda pid, sig: self.killed.append((pid, sig)))

    def test_the_command_is_a_pinned_forward_only_ssh(self):
        argv = self.tunnel().argv()
        joined = " ".join(argv)
        for want in ("-F /dev/null", "-N", "BatchMode=yes", "StrictHostKeyChecking=yes", "IdentitiesOnly=yes",
                     "ExitOnForwardFailure=yes", "StreamLocalBindUnlink=yes", "UserKnownHostsFile=/k/known",
                     "ForwardAgent=no", "ControlMaster=no", f"-L {self.dir / 'seer.sock'}:/run/aether-seer/seer.sock"):
            self.assertIn(want, joined)
        self.assertNotIn("ClearAllForwardings", joined, "it would clear the forward")
        self.assertEqual(argv[-1], "aetherseer@192.168.0.249")
        for bad in ("-oProxyCommand=x@h", "root@h; rm", "a@b c"):
            with self.assertRaises(SeerError):
                SeerTunnel(bad, "k", "k", self.dir / "s.sock")
        with self.assertRaises(SeerError):
            SeerTunnel("a@b", "k", "k", self.dir / "s.sock", remote="/run/../etc/x")

    def test_started_when_needed_restarted_at_most_every_30_s_stopped_at_the_end(self):
        t = self.tunnel()
        self.assertFalse(t.ensure(), "it needs a moment to log in")
        self.assertEqual(len(self.started), 1)
        self.assertFalse(t.ensure(), "alive, but no socket yet")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.dir / "seer.sock"))
        self.assertTrue(t.ensure())
        t.process.code = 255
        self.clock.t += 5
        self.assertFalse(t.ensure())
        self.assertEqual(len(self.started), 1, "died: not again within 30 s")
        self.clock.t += 30
        t.ensure()
        self.assertEqual(len(self.started), 2)
        t.stop()
        self.assertFalse((self.dir / "seer.sock").exists())
        sock.close()

    def test_review_in_the_daemon_s_group_and_never_started_after_stop(self):
        t = self.tunnel()
        t.ensure()
        self.assertNotIn("start_new_session", self.kwargs[0], "launchd's stop of the daemon ends it too")
        t.stop()
        self.clock.t += 60
        self.assertFalse(t.ensure())
        self.assertEqual(len(self.started), 1, "a step still running after close starts no ssh")
        self.assertIsNone(t.take_failure(), "stopped: no failure")

    def test_review_a_stale_socket_is_removed_before_ssh_starts(self):
        old = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old.bind(str(self.dir / "seer.sock"))
        old.close()
        t = self.tunnel()
        self.assertFalse(t.ensure())
        self.assertFalse((self.dir / "seer.sock").exists())
        self.assertFalse(t.ensure(), "logging in: not up")

    def test_review_a_forward_that_ended_before_it_came_up_is_a_failure(self):
        t = self.tunnel()
        t.ensure()
        t.process.code = 255
        self.clock.t += 31
        t.ensure()
        self.assertIn("before it came up (exit 255)", t.take_failure())
        self.assertIsNone(t.take_failure(), "said once")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.dir / "seer.sock"))
        self.assertTrue(t.ensure())
        t.process.code = 255
        self.clock.t += 31
        t.ensure()
        self.assertIsNone(t.take_failure(), "it came up, then ended: no failure of its own")
        sock.close()

    def test_review_its_pid_is_kept_and_one_left_before_is_ended(self):
        t = self.tunnel()
        t.ensure()
        pidfile = self.dir / "seer.pid"
        self.assertEqual(pidfile.read_text().strip(), str(t.process.pid))
        self.assertEqual(pidfile.stat().st_mode & 0o777, 0o600)
        ours = " ".join(t.argv())
        alive = self.tunnel(command_of=lambda pid: (os.getpid(), ours))
        alive.ensure()
        self.assertEqual(self.killed, [], "its parent lives (another run keeps it): left alone")
        (self.dir / "seer.pid").write_text("40001\n")
        again = self.tunnel(command_of=lambda pid: (1, ours) if pid == 40001 else None)
        again.ensure()
        self.assertEqual(self.killed, [(40001, seer_module.signal.SIGTERM)])
        self.assertEqual(pidfile.read_text().strip(), "40003")
        other = self.tunnel(command_of=lambda pid: (1, "ssh -N -L /else:/run/x aetherseer@192.168.0.249"))
        other.ensure()
        self.assertEqual(len(self.killed), 1, "not our forward: left alone")
        t.process.code = 0
        t.stop()

    def test_review_a_real_process_left_before_is_ended(self):
        """A forward whose daemon died: its parent is gone (a shell that started it in the background and ended)."""
        local = self.dir / "seer.sock"
        target = "aetherseer@192.168.0.249"
        line = (f"'{sys.executable}' -c 'import time; time.sleep(60)' -L {local}:/run/aether-seer/seer.sock {target}"
                " >/dev/null 2>&1 & echo $!")
        pid = int(subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, timeout=10).stdout)

        def gone() -> bool:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False
        try:
            for _ in range(50):
                if (seer_module._command_of(pid) or (0, ""))[0] == 1:
                    break
                time.sleep(0.05)
            ppid, seen = seer_module._command_of(pid)
            self.assertEqual(ppid, 1)
            self.assertIn(f"-L {local}:/run/aether-seer/seer.sock {target}", seen)
            (self.dir / "seer.pid").write_text(f"{pid}\n")
            t = SeerTunnel(target, "k", "k", local, popen=self.popen, clock=self.clock)
            t.ensure()
            for _ in range(100):
                if gone():
                    break
                time.sleep(0.05)
            self.assertTrue(gone())
        finally:
            if not gone():
                os.kill(pid, 9)


class ServicePartsTest(unittest.TestCase):
    def test_byte_level_tokens_back_to_text(self):
        u = service_module.bytes_to_unicode()
        space = u[ord(" ")]
        tok = {"model": {"vocab": {"<s>": 0, "<pad>": 1, "</s>": 2, "A": 3, f"{space}close": 4, f"{space}button": 5,
                                   ".": 6, f"{space}caf": 7, "Ã©": 8}},
               "added_tokens": [{"id": 0, "content": "<s>", "special": True},
                                {"id": 2, "content": "</s>", "special": True},
                                {"id": 9, "content": "<loc_1>", "special": False}]}
        d = service_module.Detokenizer(tok)
        self.assertEqual(d.decode([0, 3, 4, 5, 6, 2]), "A close button.")
        self.assertEqual(d.decode([7, 8]), "café")
        self.assertEqual(d.decode([0, 2]), "")

    def test_no_repeated_ngrams(self):
        banned = service_module.banned_ngrams
        self.assertEqual(banned([2, 0, 5, 6, 0, 5], 3), {6})
        self.assertEqual(banned([2, 0, 5], 3), set())
        self.assertEqual(banned([2, 0, 5, 6], 0), set())

    def test_a_manifest_is_checked_before_loading(self):
        d = Path(tempfile.mkdtemp())
        try:
            files = {}
            for name in service_module.MODEL_FILES:
                (d / name).write_bytes(name.encode())
                files[name] = hashlib.sha256(name.encode()).hexdigest()
            manifest = {"files": files, "generation": {"decoder_start_token_id": 2, "eos_token_id": 2,
                                                       "max_new_tokens": 20, "no_repeat_ngram_size": 3}}
            (d / "manifest.json").write_text(json.dumps(manifest))
            self.assertEqual(service_module.read_manifest(d)["generation"]["eos_token_id"], 2)
            (d / "decoder.bin").write_bytes(b"other")
            with self.assertRaisesRegex(RuntimeError, "sha256"):
                service_module.read_manifest(d)
            (d / "decoder.bin").write_bytes(b"decoder.bin")
            manifest["generation"]["repetition_penalty"] = 1.2
            (d / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(RuntimeError, "does not apply"):
                service_module.read_manifest(d)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_the_service_imports_only_the_standard_library(self):
        code = ("import sys, importlib.util\nspec = importlib.util.spec_from_file_location('s', sys.argv[1])\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "print(sorted(k for k in ('numpy', 'openvino', 'PIL', 'torch') if k in sys.modules))")
        for script in ("seer_service.py", "convert_icon_caption.py"):
            done = subprocess.run([sys.executable, "-I", "-c", code, str(DEPLOY / script)], capture_output=True,
                                  text=True, timeout=60)
            self.assertEqual(done.stdout.strip(), "[]", done.stderr)


class ConvertTest(unittest.TestCase):
    """The renames from the original (remote-code) Florence-2 to transformers' native one."""

    ORIGINAL = ["vision_tower.convs.0.proj.weight", "vision_tower.convs.1.norm.bias",
                "vision_tower.blocks.2.5.spatial_block.conv1.fn.dw.weight",
                "vision_tower.blocks.2.5.spatial_block.window_attn.norm.weight",
                "vision_tower.blocks.2.5.spatial_block.window_attn.fn.qkv.weight",
                "vision_tower.blocks.2.5.spatial_block.window_attn.fn.proj.bias",
                "vision_tower.blocks.0.0.spatial_block.conv2.fn.dw.bias",
                "vision_tower.blocks.0.0.spatial_block.ffn.norm.weight",
                "vision_tower.blocks.0.0.spatial_block.ffn.fn.net.fc1.weight",
                "vision_tower.blocks.3.0.channel_block.channel_attn.norm.bias",
                "vision_tower.blocks.3.0.channel_block.channel_attn.fn.qkv.bias",
                "vision_tower.blocks.3.0.channel_block.ffn.fn.net.fc2.weight",
                "image_projection", "image_proj_norm.weight", "image_pos_embed.row_embeddings.weight",
                "visual_temporal_embed.pos_idx_to_embed", "language_model.model.shared.weight",
                "language_model.model.encoder.layers.0.self_attn.k_proj.weight",
                "language_model.model.decoder.layernorm_embedding.bias", "language_model.lm_head.weight",
                "language_model.final_logits_bias", "vision_tower.norms.weight", "vision_tower.head.weight",
                "something.else"]
    NATIVE = ["model.vision_tower.convs.0.conv.weight", "model.vision_tower.convs.1.norm.bias",
              "model.vision_tower.blocks.2.5.spatial_block.conv1.weight",
              "model.vision_tower.blocks.2.5.spatial_block.norm1.weight",
              "model.vision_tower.blocks.2.5.spatial_block.window_attn.qkv.weight",
              "model.vision_tower.blocks.2.5.spatial_block.window_attn.proj.bias",
              "model.vision_tower.blocks.0.0.spatial_block.conv2.bias",
              "model.vision_tower.blocks.0.0.spatial_block.norm2.weight",
              "model.vision_tower.blocks.0.0.spatial_block.ffn.fc1.weight",
              "model.vision_tower.blocks.3.0.channel_block.norm1.bias",
              "model.vision_tower.blocks.3.0.channel_block.channel_attn.qkv.bias",
              "model.vision_tower.blocks.3.0.channel_block.ffn.fc2.weight",
              "model.multi_modal_projector.image_projection.weight",
              "model.multi_modal_projector.image_proj_norm.weight",
              "model.multi_modal_projector.image_position_embed.row_embeddings.weight",
              "model.multi_modal_projector.visual_temporal_embed.pos_idx_to_embed",
              "model.language_model.shared.weight", "model.language_model.encoder.layers.0.self_attn.k_proj.weight",
              "model.language_model.decoder.layernorm_embedding.bias", "lm_head.weight"]

    def test_every_original_name_maps_or_is_dropped_or_is_reported(self):
        mapped, left = convert_module.remap(self.ORIGINAL)
        self.assertEqual(list(mapped.values()), self.NATIVE)
        self.assertEqual(left, ["something.else"])

    def test_the_vision_config_and_the_generation_rules(self):
        v = convert_module.native_vision({"dim_embed": [128, 256, 512, 1024], "depths": [1, 1, 9, 1],
                                          "patch_size": [7, 3, 3, 3], "patch_stride": [4, 2, 2, 2],
                                          "patch_padding": [3, 1, 1, 1], "patch_prenorm": [False, True, True, True],
                                          "num_heads": [4, 8, 16, 32], "num_groups": [4, 8, 16, 32],
                                          "window_size": 12, "projection_dim": 768,
                                          "visual_temporal_embedding": {"type": "COSINE",
                                                                        "max_temporal_embeddings": 100},
                                          "image_pos_embed": {"type": "learned_abs_2d", "max_pos_embeddings": 50}})
        self.assertEqual((v["embed_dim"], v["projection_dim"], v["max_position_embeddings"]),
                         ([128, 256, 512, 1024], 768, 50))
        florence = {"bos_token_id": 0, "decoder_start_token_id": 2, "early_stopping": True, "eos_token_id": 2,
                    "forced_bos_token_id": 0, "forced_eos_token_id": 2, "no_repeat_ngram_size": 3,
                    "num_beams": 3, "pad_token_id": 1, "_from_model_config": True}
        rules = convert_module.generation_rules(florence, {})
        self.assertEqual(rules, {"decoder_start_token_id": 2, "eos_token_id": 2, "pad_token_id": 1,
                                 "forced_bos_token_id": 0, "forced_eos_token_id": 2, "no_repeat_ngram_size": 3,
                                 "max_new_tokens": 20})
        self.assertLessEqual(set(rules), set(service_module.GENERATION_KEYS), "the service applies every rule")
        with self.assertRaises(SystemExit):
            convert_module.generation_rules(dict(florence, repetition_penalty=1.3), {})
        self.assertTrue(convert_module.generation_rules(dict(florence, repetition_penalty=1.0), {}))

    def test_review_the_reference_decodes_by_the_service_s_rules(self):
        """12-14 (review): a rule only the text config has is applied by both, and its source is recorded."""
        gen = {"decoder_start_token_id": 2, "eos_token_id": 2, "pad_token_id": 1}
        text = {"forced_bos_token_id": 0, "forced_eos_token_id": 2, "no_repeat_ngram_size": 3}
        rules = convert_module.generation_rules(gen, text)
        settings = convert_module.reference_settings(rules)
        self.assertEqual({k: settings[k] for k in rules}, rules)
        self.assertEqual((settings["num_beams"], settings["do_sample"], settings["max_new_tokens"]), (1, False, 20))
        self.assertEqual(convert_module.rule_sources(gen, rules, text),
                         {"decoder_start_token_id": "generation_config.json", "eos_token_id": "generation_config.json",
                          "pad_token_id": "generation_config.json", "forced_bos_token_id": "text_config",
                          "forced_eos_token_id": "text_config", "no_repeat_ngram_size": "text_config",
                          "max_new_tokens": "OmniParser"})
        source = (DEPLOY / "convert_icon_caption.py").read_text()
        self.assertIn("GenerationConfig(**reference_settings(rules))", source)
        self.assertIn("model.generation_config = gen_cfg", source)

    def test_g16_the_language_model_s_rules_overrule_generation_config(self):
        """12-14 (on the G16): icon_caption's generation_config.json says eos 1 and pad 0 (<pad> and <s>); the
        original generate decoded by the text config's (eos 2, pad 1), and so must the reference and the service."""
        gen = {"_from_model_config": True, "bos_token_id": 2, "decoder_start_token_id": 2, "early_stopping": True,
               "eos_token_id": 1, "forced_bos_token_id": 0, "forced_eos_token_id": 2, "no_repeat_ngram_size": 3,
               "num_beams": 3, "pad_token_id": 0, "transformers_version": "4.46.1"}
        text = {"bos_token_id": 0, "decoder_start_token_id": 2, "eos_token_id": 2, "pad_token_id": 1,
                "forced_bos_token_id": 0, "forced_eos_token_id": 2, "no_repeat_ngram_size": 3, "min_length": 0,
                "num_beams": 3, "max_length": 20, "repetition_penalty": 1.0, "encoder_no_repeat_ngram_size": 0,
                "bad_words_ids": None, "suppress_tokens": None, "d_model": 768}
        rules = convert_module.generation_rules(gen, text)
        self.assertEqual(rules, {"decoder_start_token_id": 2, "eos_token_id": 2, "pad_token_id": 1,
                                 "forced_bos_token_id": 0, "forced_eos_token_id": 2, "no_repeat_ngram_size": 3,
                                 "min_length": 0, "max_new_tokens": 20})
        self.assertEqual(convert_module.overruled(gen, rules), {"eos_token_id": 1, "pad_token_id": 0})
        self.assertEqual(convert_module.rule_sources(gen, rules, text)["eos_token_id"], "text_config")
        with self.assertRaises(SystemExit):   # a logits rule in the text config the service would not apply
            convert_module.generation_rules(gen, dict(text, repetition_penalty=1.2))

    def test_g16_a_gpu_is_seen_however_openvino_numbers_it(self):
        """12-14 (on the G16): OpenVINO lists GPU.0 and GPU.1, never a bare GPU; the check still runs on the iGPU."""
        present = convert_module.gpu_present
        self.assertTrue(present(["CPU", "GPU.0", "GPU.1"]))
        self.assertTrue(present(["CPU", "GPU"]))
        self.assertFalse(present(["CPU", "NPU"]))
        source = (DEPLOY / "convert_icon_caption.py").read_text()
        self.assertNotIn('"GPU" in ov.Core().available_devices', source)

    def test_review_image_features_in_every_form(self):
        class Tensor:
            def __init__(self, name):
                self.name, self.shape = name, (1, 5, 768)

        class Output:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        projected, hidden = Tensor("projected"), Tensor("hidden")
        pick = convert_module.image_features
        self.assertIs(pick(Output(last_hidden_state=hidden, pooler_output=projected)), projected)
        self.assertIs(pick((hidden, projected)), projected)
        self.assertIs(pick(projected), projected, "a plain tensor of a 1-crop batch is no tuple to index")
        self.assertIs(pick((projected,)), projected)
        with self.assertRaises(SystemExit):
            pick(Output(last_hidden_state=hidden, pooler_output=None))
        states = convert_module.hidden_states
        self.assertIs(states(Output(last_hidden_state=hidden)), hidden)
        self.assertIs(states((hidden, projected)), hidden)
        self.assertIs(states(hidden), hidden)
        with self.assertRaises(SystemExit):
            states(Output())


class DeployTest(unittest.TestCase):
    def test_the_unit_is_locked_down(self):
        unit = (DEPLOY / "aether-seer.service").read_text()
        for line in ("User=ych", "SupplementaryGroups=render", "PrivateNetwork=yes", "ProtectSystem=strict",
                     "Nice=10", "MemoryMax=4G", "RuntimeDirectory=aether-seer",
                     "CacheDirectory=aether-seer", "StateDirectory=aether-seer",
                     "Environment=OPENVINO_TELEMETRY_OPTOUT=1", "Environment=SEER_SOCKET=/run/aether-seer/seer.sock",
                     "NoNewPrivileges=yes",
                     # 12-14 (review): no home but its own two folders, no /run/user (ych's session bus), no device
                     # but the GPU's, the model read-only
                     "ProtectHome=tmpfs", "BindReadOnlyPaths=/home/ych/aether-seer/venv /home/ych/aether-seer/app",
                     "InaccessiblePaths=/run/user", "DevicePolicy=closed", "DeviceAllow=char-drm rw",
                     "ReadOnlyPaths=-/var/lib/aether-seer/ir", "SystemCallFilter=@system-service",
                     "ProtectProc=invisible", "ProtectClock=yes", "RestrictNamespaces=yes", "CapabilityBoundingSet=",
                     "RuntimeDirectoryPreserve=yes"):
            self.assertIn(f"\n{line}\n", unit)
        self.assertNotIn("PrivateDevices", unit, "the iGPU is a device")
        self.assertNotIn("ProtectHome=read-only", unit, "tmpfs: ych's home is not there at all")
        root = [l for l in unit.splitlines() if "=+" in l]
        self.assertEqual(len(root), 1, "one step as root: the jail's bind")
        self.assertIn("mount --bind /run/aether-seer /srv/aether-seer-jail/run/aether-seer", root[0])
        self.assertIn("remount,bind,ro", root[0])

    def test_review_the_forward_only_login_is_chrooted(self):
        """12-14 (review): permitopen/PermitOpen limit TCP only; a jail limits which unix sockets a -L reaches."""
        readme = (DEPLOY / "README.md").read_text()
        match = readme[readme.index("Match User aetherseer"):]
        match = match[:match.index("```")]
        self.assertIn("ChrootDirectory /srv/aether-seer-jail", match)
        self.assertIn("AllowStreamLocalForwarding local", match)
        self.assertIn("-L /tmp/seer-no.sock:/run/dbus/system_bus_socket", readme, "the check that it holds")
        self.assertNotIn("reaches only this socket", readme)

    def test_pinned(self):
        runtime = (DEPLOY / "requirements-runtime.txt").read_text().split("\n")
        convert = (DEPLOY / "requirements-convert.txt").read_text().split("\n")
        for want in ("openvino==2026.5.1", "openvino-telemetry==2026.5.1"):
            self.assertIn(want, runtime)
            self.assertIn(want, convert)
        self.assertIn("transformers==5.27.1", convert)
        for line in runtime + convert:
            if line and not line.startswith("#"):
                self.assertRegex(line, r"^[a-z-]+==[0-9.]+$")
        numpy = next(l for l in runtime if l.startswith("numpy=="))
        self.assertLess(tuple(int(x) for x in numpy.split("==")[1].split(".")[:2]), (2, 6))
        self.assertFalse(any(l.startswith(("einops", "timm")) for l in convert))


class SettingsTest(unittest.TestCase):
    def test_off_by_default_and_read_as_every_other_flag(self):
        code = ("import importlib, os, sys\nfrom aether.config import settings\nfor v in sys.argv[1:]:\n"
                "    os.environ['AETHER_SEER'] = v\n    print(importlib.reload(settings).SEER)\n"
                "os.environ.pop('AETHER_SEER')\ns = importlib.reload(settings)\n"
                "print(s.SEER, s.SEER_NAMES_PER_DAY, s.SEER_SOCKET == s.DATA_DIR / 'run' / 'seer.sock', s.SEER_HOST)\n"
                "os.environ['AETHER_VM_HOST'] = 'local'\nprint(repr(importlib.reload(settings).SEER_HOST))")
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path), AETHER_VM_HOST="aethervm@192.168.0.249")
        for k in ("AETHER_SEER", "AETHER_SEER_HOST", "AETHER_SEER_SOCKET", "AETHER_SEER_NAMES_PER_DAY"):
            env.pop(k, None)
        done = subprocess.run([sys.executable, "-c", code, "0", " off", "1", " yes "], capture_output=True,
                              text=True, env=env, timeout=60)
        self.assertEqual(done.stdout.split("\n")[:6],
                         ["False", "False", "True", "True", "False 300 True aetherseer@192.168.0.249", "''"],
                         done.stderr)


class DaemonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def eyes(self):
        return Eyes(RecordedKit("live-words", None), Vocabulary(None), None)

    def test_attached_only_when_on_and_closed_at_shutdown(self):
        from aether import daemon
        from aether.config import settings

        class App:
            pass

        with mock.patch.object(settings, "SEER", False):
            app, eyes = App(), self.eyes()
            daemon._attach_seer(app, eyes)
            self.assertIsNone(eyes.seer)
            daemon._detach_seer(app)
        with mock.patch.object(settings, "SEER", True), mock.patch.object(settings, "DATA_DIR", self.tmp), \
                mock.patch.object(settings, "SEER_HOST", "aetherseer@192.168.0.249"), \
                mock.patch.object(settings, "SEER_SOCKET", self.tmp / "run" / "seer.sock"), \
                mock.patch.object(Seer, "start") as start:
            app, eyes = App(), self.eyes()
            daemon._attach_seer(app, eyes)
            self.assertIsInstance(eyes.seer, Seer)
            self.assertIs(app.seer, eyes.seer)
            start.assert_called_once()
            self.assertEqual(eyes.seer.path, self.tmp / "mind" / "seer.json")
            self.assertEqual(eyes.seer.per_day, 300)
            self.assertEqual(eyes.seer.tunnel.target, "aetherseer@192.168.0.249")
            with mock.patch.object(Seer, "close") as close:
                daemon._detach_seer(app)
                close.assert_called_once()
        with mock.patch.object(settings, "SEER", True), mock.patch.object(settings, "SEER_HOST", ""), \
                mock.patch.object(settings, "DATA_DIR", self.tmp), mock.patch.object(Seer, "start"):
            app, eyes = App(), self.eyes()
            daemon._attach_seer(app, eyes)
            self.assertIsNone(eyes.seer.tunnel, "no host: the socket is someone else's to provide")
        with mock.patch.object(settings, "SEER", True), mock.patch.object(settings, "SEER_HOST", "bad host"):
            app, eyes = App(), self.eyes()
            daemon._attach_seer(app, eyes)
            self.assertIsNone(eyes.seer, "trouble leaves the eyes as they were")

    def test_the_daemon_attaches_and_detaches_it(self):
        import inspect

        from aether import daemon
        self.assertIn("_attach_seer(app, eyes)", inspect.getsource(daemon._attach_eyes))
        self.assertIn("_detach_seer(app)", inspect.getsource(daemon.run))


class AskTest(unittest.TestCase):
    def test_the_set_through_the_seer_one_crop_a_call(self):
        served = Served(FakeEngine(CAPTIONS))
        ask = _load("seer_ask", ROOT / "scripts" / "seer_ask.py")
        out = served.dir / "answers.json"
        try:
            with mock.patch("builtins.print"):
                self.assertEqual(ask.main(["--socket", str(served.path), "--out", str(out)]), 0)
            rows = json.loads(out.read_text())
            labels = json.loads((SET / "labels.json").read_text())
            self.assertEqual(len(rows), len(labels))
            self.assertEqual(served.service.engine.seen, [1] * len(labels))
            by = {r["dh"]: (r["raw"], r["name"]) for r in rows}
            self.assertEqual(by["0001130705130101"], ("A close button", "close"))
            self.assertEqual(by["0001010101030101"], ("a settings or gear icon", "settings or gear"))
            self.assertEqual(by["0101616161610101"], (None, None))
        finally:
            served.close()


class LongrunTest(unittest.TestCase):
    def test_the_check_says_on_off_and_named(self):
        check = _load("longrun_check_m41", ROOT / "scripts" / "longrun_check.py")
        tmp = Path(tempfile.mkdtemp())
        try:
            with mock.patch.object(check, "DATA_DIR", tmp):
                self.assertEqual(check._seer_note(), "; seer off")
                (tmp / "mind").mkdir()
                (tmp / "mind" / "seer.json").write_text(json.dumps({"on": True, "named": 17, "named_today": 5,
                                                                    "promoted": 2}))
                self.assertEqual(check._seer_note(), "; seer on, named 17 (5 asked today, 2 made words)")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


class PickDeviceTest(unittest.TestCase):
    """The seer runs on the Intel iGPU and never on the RTX 4060 that serves the 9B."""

    def _core(self, devices):
        class Core:
            available_devices = list(devices)

            def get_property(self, dev, key):
                return devices[dev]
        return Core()

    def _pick(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("seer_service_pick", ROOT / "deploy" / "seer" / "seer_service.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.pick_device

    def test_the_intel_gpu_is_picked_even_after_the_nvidia_one(self):
        pick = self._pick()
        core = self._core({"CPU": "Intel(R) Core(TM) Ultra 9 185H", "GPU.0": "NVIDIA GeForce RTX 4060 Laptop GPU (dGPU)",
                           "GPU.1": "Intel(R) Arc(TM) Graphics (iGPU)"})
        self.assertEqual(pick(core, "GPU"), "GPU.1")

    def test_g16_the_model_is_computed_in_f32(self):
        """12-14 (on the G16): f16 on the iGPU chose other tokens than transformers on 2 of 39 crops; f32 on none."""
        config = service_module.compile_config
        self.assertEqual(service_module.PRECISION, "f32")
        self.assertEqual(config("f32"), {"PERFORMANCE_HINT": "LATENCY", "INFERENCE_PRECISION_HINT": "f32"})
        self.assertEqual(config(""), {"PERFORMANCE_HINT": "LATENCY"})
        with self.assertRaises(RuntimeError):
            config("int8")
        self.assertIn("\nEnvironment=SEER_PRECISION=f32\n", (DEPLOY / "aether-seer.service").read_text())

    def test_only_the_nvidia_gpu_is_refused(self):
        pick = self._pick()
        core = self._core({"CPU": "x", "GPU": "NVIDIA GeForce RTX 4060 Laptop GPU (dGPU)"})
        with self.assertRaises(RuntimeError):
            pick(core, "GPU")
        with self.assertRaises(RuntimeError):
            pick(core, "GPU")
