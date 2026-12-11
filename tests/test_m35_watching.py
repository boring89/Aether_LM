"""M35: watching videos and its own experiments moving (AETHER_VIDEO), with fake reflexes and eyes."""

from __future__ import annotations

import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.lab import world
from aether.perception.vision import PerceptionError
from aether.security import Budgets


class FakeKit:
    """VideoKit's interface, without ffmpeg."""

    def __init__(self):
        self.encoded = []

    def probe(self, path):
        return {"duration": 12.0, "width": 640, "height": 360, "has_audio": True}

    def frames(self, path, out_dir, every=1.0, max_frames=60, side=448):
        out = []
        for i in range(12):
            frame = Path(out_dir) / f"f{i:03d}.jpg"
            frame.write_bytes(b"\xff\xd8\xff")
            out.append({"t": float(i), "path": str(frame)})
        return out

    def analyse(self, frames):
        motion = [None] + [0.01] * 5 + [0.2, 0.3] + [0.01] * 4
        return {"frames": [{"t": f["t"], "labels": [], "change": 0.1, "motion": m, "faces": 0, "people": 1}
                           for f, m in zip(frames, motion)],
                "cuts": [6.0], "timeline": [{"start": 0, "end": 6, "label": "sea", "confidence": 0.8},
                                            {"start": 6, "end": 12, "label": "bird", "confidence": 0.7}],
                "motion": [m or 0.0 for m in motion], "labels": [{"label": "sea", "confidence": 0.6}],
                "people_max": 1, "faces_max": 0, "_frames": frames}

    def keyframes(self, analysis, count=5):
        frames = analysis["_frames"]
        return [frames[0], frames[6], frames[7]]

    def audio(self, path, out_wav, seconds=60):
        Path(out_wav).write_bytes(b"RIFF")
        return Path(out_wav)

    def encode(self, frame_paths, out_mp4, fps=10):
        self.encoded.append(len(frame_paths))
        Path(out_mp4).write_bytes(b"mp4")
        return Path(out_mp4)


class FakeEars:
    def listen(self, path):
        return {"labels": [{"label": "waves", "confidence": 0.9}], "timeline": []}


class FakeVision:
    def render(self, text, out, width=800, height=400, font_size=14, workdir=None):
        Path(out).write_bytes(b"png")
        return Path(out)


class FakeEyes:
    def __init__(self, together=True):
        self.together, self.calls = together, []

    def available(self):
        return True

    def describe_many(self, images, question, labels=None, max_tokens=350):
        self.calls.append(("many", len(images), labels))
        if not self.together:
            raise PerceptionError("MODEL_FAILED", "one image only")
        return "Waves roll in; at 6 s a gull lands and then flies off."

    def describe(self, image, question=""):
        self.calls.append(("one", image))
        return "A gull over the sea."


class Watcher:
    def __init__(self):
        self.prompts = []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.prompts.append(system)
        if system.startswith("You are Aether. You just watched"):
            return ModelReply("我看到海浪一直湧上來，六秒時一隻海鷗降落又飛走。")
        if system.startswith("You are Aether. You are in a small physics lab") or "EXPERIMENT:" in system:
            return ModelReply("EXPERIMENT: bounce height=1 e=0.7\nWHY: 想看球彈幾次\nPREDICTION: first_bounce 0.5 m")
        if system.startswith("You are Aether. You set up this experiment"):
            return ModelReply("LESSON: 球每次彈得更低。\nNEXT: 試試更彈的球。")
        return ModelReply("NONE")


class WatchingTest(unittest.TestCase):
    def make(self, together=True, video=True):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Watcher()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, video=video)
        if video:
            self.kit, self.eyes = FakeKit(), FakeEyes(together)
            v = self.app.video
            v.kit, v.vision, v.eyes, v.ears = self.kit, FakeVision(), self.eyes, FakeEars()
        d = self.drives = self.app.drives
        d.rng = random.Random(2)
        self.app.start()
        if video:
            clip = self.tmp / "sea.mp4"
            clip.write_bytes(b"mp4")
            self.app.video.library.add(clip, "Gull at the sea", "A gull over the waves", "commons", "CC BY", "u1",
                                       duration=12.0)

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_off_by_default(self):
        from aether.config import settings
        self.make(video=None)
        self.assertFalse(settings.VIDEO)
        self.assertIsNone(self.app.video)
        self.assertFalse(self.drives.should_watch(10 ** 6))

    def test_it_watches_with_reflexes_then_eyes(self):
        self.make()
        self.assertTrue(self.drives.should_watch(10 ** 5))
        result = self.drives.watch_something()
        self.assertEqual((result["title"], result["eyes"], result["cuts"]), ("Gull at the sea", "together", 1))
        many = self.eyes.calls[0]
        self.assertEqual((many[0], many[1], many[2][1]), ("many", 3, "Frame 2, at 6 s:"))
        prompt = [p for p in self.model.prompts if p.startswith("You are Aether. You just watched")][-1]
        for part in ("0–6 s sea; 6–12 s bird", "Scene changes at: 6 s", "Most movement around 7 s",
                     "waves 90%", "a gull lands"):
            self.assertIn(part, prompt)
        watching = self.drives.inner["watching"]
        self.assertFalse(watching["looking"])
        self.assertEqual(len(watching["keyframes"]), 3)
        self.assertTrue(watching["note"])
        frames = list((self.tmp / "data" / "video_frames").rglob("*.jpg"))
        self.assertEqual(len(frames), 3)  # only the keyframes are kept
        self.assertIsNotNone(self.app.video.library.get(result["id"])["watched"])
        self.assertIsNone(self.drives.watch_something())  # nothing new left

    def test_one_frame_at_a_time_when_the_eyes_take_one(self):
        self.make(together=False)
        self.assertEqual(self.drives.watch_something()["eyes"], "one by one")
        self.assertEqual(sum(1 for c in self.eyes.calls if c[0] == "one"), 3)

    def test_an_experiment_is_watched_moving(self):
        self.make()
        seen = self.drives.watch_animation(world.animation("bounce", {}, world.run("bounce", {})), "lab-bounce-1")
        self.assertIn("gull", seen)  # the fake eyes say the same of everything
        self.assertEqual(self.kit.encoded, [40])
        self.assertTrue((self.tmp / "data" / "animations" / "lab-bounce-1.mp4").exists())
        bad = self.app.drives.request("Video.Animate", {"frames": ["@bg #fff"], "name": "../x"}).wait(10)
        self.assertFalse(bad.ok)


class AnimationTest(unittest.TestCase):
    def test_the_path_grows_frame_by_frame(self):
        for kind in world.KINDS:
            result = world.run(kind, {})
            frames = world.animation(kind, {}, result, frames=20)
            self.assertEqual(len(frames), 20)
            sizes = [len(f.splitlines()) for f in frames]
            self.assertEqual(sizes, sorted(sizes), kind)
            self.assertLess(sizes[0], sizes[-1], kind)
            self.assertIn("#d50000", frames[0], kind)  # the moving marker
            still = world.drawing(kind, {}, result).splitlines()
            self.assertEqual(set(frames[-1].splitlines()) - {l for l in frames[-1].splitlines() if "#d50000" in l},
                             set(still), kind)


if __name__ == "__main__":
    unittest.main()
