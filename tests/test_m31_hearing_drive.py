"""M31: listening to the sound library and composing tunes, as Aether's activities (AETHER_HEARING)."""

from __future__ import annotations

import random
import shutil
import tempfile
import unittest
import wave
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.security import Budgets

TUNE = "X:1\nT:冬夜\nM:3/4\nL:1/8\nQ:1/4=72\nK:Am\nA2 c2 e2 | d2 c2 B2 | A6 | z6 |"
MAJOR = "X:1\nT:冬夜\nM:3/4\nL:1/8\nQ:1/4=72\nK:C\nC2 E2 G2 | c6 |"


class FakeKit:
    def __init__(self):
        self.listened = []

    def listen(self, path):
        self.listened.append(Path(path).name)
        return {"duration": 4.0, "labels": [{"label": "bird", "confidence": 0.9}, {"label": "wind", "confidence": 0.4}],
                "timeline": [{"start": 0, "end": 3, "label": "bird", "confidence": 0.9}],
                "loudness": [0.2] * 20, "peak": 0.5, "vector": {"bird": 0.9, "wind": 0.4}, "windows": 7}


class Musician:
    def __init__(self, revise="KEEP"):
        self.revise, self.prompts = revise, []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.prompts.append(system)
        if "sound library" in system:
            return ModelReply("我聽到鳥叫和一點風聲，跟標題說的森林早晨一致。")
        if system.startswith("You are Aether. You compose"):
            return ModelReply("```\n" + TUNE + "\n```")
        if system.startswith("You meant to write a tune"):
            return ModelReply(self.revise)
        return ModelReply("NONE")


class Clock:
    def __init__(self):
        self.t = 5_000_000.0

    def __call__(self):
        return self.t


class HearingDriveTest(unittest.TestCase):
    def make(self, revise="KEEP", hearing=True):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Musician(revise)
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, hearing=hearing)
        self.clock = Clock()
        d = self.drives = self.app.drives
        d.clock, d.rng = self.clock, random.Random(5)
        d.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                       awake_since=self.clock.t)
        self.app.start()
        if hearing:
            self.kit = self.app.hearing.kit = FakeKit()
            sound = self.tmp / "forest.wav"
            with wave.open(str(sound), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000), w.writeframes(b"\0\0" * 8000)
            self.app.hearing.library.add(sound, "Forest morning", "Birds at dawn", "test", "CC0", "u1", duration=1.0)

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_off_by_default(self):
        from aether.config import settings
        self.make(hearing=None)
        self.assertFalse(settings.HEARING)
        self.assertIsNone(self.app.hearing)
        self.assertFalse(self.drives.should_listen(10 ** 6))
        self.assertFalse(self.drives.should_compose(10 ** 6))

    def test_it_listens_and_says_what_its_ears_heard(self):
        self.make()
        self.assertTrue(self.drives.should_listen(10 ** 5))
        result = self.drives.listen_to_something()
        self.assertEqual(result["title"], "Forest morning")
        self.assertIn("bird 90%", self.model.prompts[-1])
        self.assertIn("You do not hear the way people do", self.model.prompts[-1])
        hearing = self.drives.inner["hearing"]
        self.assertEqual((hearing["id"], hearing["listening"], hearing["labels"][0]), (1, False, ["bird", 0.9]))
        self.assertTrue(hearing["note"])
        self.assertIsNotNone(self.app.hearing.library.get(1)["heard"])
        self.assertEqual(self.drives.inner["to_map"][-1]["kind"], "heard")
        self.assertIsNone(self.drives.listen_to_something())  # nothing new left

    def test_it_composes_listens_back_and_keeps_the_tune(self):
        self.make()
        result = self.drives.compose_something()
        self.assertEqual((result["title"], result["key"], result["revised"]), ("冬夜", "A minor", False))
        music = self.tmp / "data" / "music"
        self.assertEqual(len(list(music.glob("*.abc"))), 1)
        if shutil.which("afconvert"):  # kept small: a 96 kbps request failed on mono 22 kHz and left a WAV (12-11)
            self.assertEqual((len(list(music.glob("*.m4a"))), len(list(music.glob("*.wav")))), (1, 0))
        else:
            self.assertEqual(len(list(music.glob("*.wav"))), 1)
        self.assertTrue(any("bird 90%" in p and "A minor" in p for p in self.model.prompts
                            if p.startswith("You meant")))  # it hears its own tune back, with its facts
        self.assertEqual(self.drives.inner["tunes"][-1]["title"], "冬夜")
        self.assertIn("composed «冬夜»", self.drives.inner["doings"][-1][1])

    def test_it_rewrites_a_tune_once_after_listening(self):
        self.make(revise=MAJOR)
        result = self.drives.compose_something()
        self.assertTrue(result["revised"])
        self.assertEqual(result["key"], "C major")
        self.assertEqual(len(list((self.tmp / "data" / "music").glob("*.abc"))), 2)

    def test_a_reply_without_a_tune_makes_nothing(self):
        self.make()
        self.model.chat = lambda messages, tools=None: ModelReply("I would rather not.")
        self.assertIsNone(self.drives.compose_something())


if __name__ == "__main__":
    unittest.main()
