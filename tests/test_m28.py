"""M28: an image library, two layers of vision, drawing, and a garden. Built but off (AETHER_SIGHT)."""

from __future__ import annotations

import glob
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.perception.vision import VisionKit
from aether.security import Budgets
from aether.sight.component import GardenComponent, SightComponent
from aether.sight.garden import STEP, Garden, daylight_at, season_at
from aether.sight.library import ImageLibrary

SUMMER, WINTER = 1782864000.0, 1798761600.0  # 2026-07-01 and 2027-01-01, local time near enough
PICTURES = sorted(glob.glob("/Library/User Pictures/Animals/*.heic"))


class Clock:
    def __init__(self):
        self.t = 2_000_000.0

    def __call__(self):
        return self.t


class GardenTest(unittest.TestCase):
    def run_days(self, garden, clock, days, tend):
        for _ in range(days):
            clock.t += 4 * STEP
            garden.advance()
            if tend:
                for i in garden.describe()["needs_care"][:3]:
                    garden.act("water" if garden.state["beds"][i]["water"] < 0.25 else "weed", i)
                for i, bed in enumerate(garden.state["beds"]):
                    if bed["stage"] == "seeding" and bed["age"] > 30:
                        garden.act("harvest", i)

    def test_what_is_done_today_shows_days_later(self):
        left, tended = Clock(), Clock()
        left.t = tended.t = SUMMER  # M31: in a winter a garden left alone dries slower
        g1, g2 = Garden(None, clock=left), Garden(None, clock=tended)
        self.run_days(g1, left, 14, tend=False)
        self.run_days(g2, tended, 14, tend=True)
        alive = lambda g: sum(b["stage"] not in ("empty", "dead") for b in g.state["beds"])  # noqa: E731
        self.assertLessEqual(alive(g1), 1)  # left alone, it (all but) died: a self-sown one may still be dying
        self.assertGreater(alive(g2), alive(g1))
        self.assertGreater(g2.state["harvested"], 0)
        self.assertTrue(any("sowed itself" in e or "Aether" in e for e in g2.state["events"]))

    def test_the_seasons_follow_the_real_date(self):
        self.assertEqual((season_at(SUMMER), season_at(WINTER)), ("summer", "winter"))
        self.assertGreater(daylight_at(SUMMER), 14.0)  # at 35°N: about 14.5 h in midsummer, 9.6 h in midwinter
        self.assertLess(daylight_at(WINTER), 10.0)
        grown = {}
        for name, start in (("summer", SUMMER), ("winter", WINTER)):
            clock = Clock()
            clock.t = start
            g = Garden(None, clock=clock)
            weathers = []
            for _ in range(40):
                clock.t += STEP
                g.advance()
                weathers.append(g.state["weather"])
                for i in range(len(g.state["beds"])):
                    g.state["beds"][i]["water"], g.state["beds"][i]["weeds"] = 0.6, 0.0  # well kept
            grown[name] = sum(b["age"] for b in g.state["beds"] if b["species"])
            self.assertEqual(g.describe()["season"], name)
            self.assertEqual("frost" in weathers, name == "winter")
        self.assertLess(grown["winter"], 0.8 * grown["summer"])  # it grows slower in winter

    def test_it_keeps_its_history_and_refuses_nonsense(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            clock = Clock()
            g = Garden(tmp / "garden.json", clock=clock)
            self.assertIn("planted", g.act("plant", 0, species="poppy"))
            self.assertIn("not free", g.act("plant", 0, species="bean"))
            with self.assertRaises(ValueError):
                g.act("burn", 0)
            with self.assertRaises(ValueError):
                g.act("plant", 99, species="poppy")
            clock.t += 2 * 86400
            g.advance()
            again = Garden(tmp / "garden.json", clock=clock)
            self.assertEqual(again.state["steps"], g.state["steps"])
            self.assertEqual(again.state["beds"][0]["species"], "poppy")
            self.assertIn("@bg", again.drawing())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FakeVision:
    def __init__(self):
        self.rendered = []

    def look(self, image):
        return {"width": 100, "height": 100, "labels": [{"label": "bird", "confidence": 0.4}],
                "attention": [{"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5, "confidence": 0.6}],
                "objects": [{"x": 0.0, "y": 0.0, "w": 1.0, "h": 0.9, "confidence": 0.8}],
                "faces": 0, "text": [], "featureprint": [0.1] * 8, "brightness": 0.4, "colourfulness": 0.2}

    def crop(self, image, out, box=(0, 0, 1, 1), max_side=768):
        Path(out).write_bytes(b"png")
        return Path(out)

    def render(self, text, out, width, height, size):
        self.rendered.append(text)
        Path(out).write_bytes(b"png")
        return Path(out)


class FakeEyes:
    def __init__(self):
        self.asked = []

    def available(self):
        return True

    def describe(self, image, question):
        self.asked.append(question)
        return "A bald eagle's head, white feathers and a yellow beak." if "closer" not in question else "An eye."


class Painter:
    """The model: answers the looking, drawing and garden prompts."""

    def __init__(self):
        self.prompts = []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.prompts.append(system[:60])
        if "image library" in system:
            return ModelReply("我看到一隻白頭鷹的頭，黃色的喙，和標題一致。")
        if system.startswith("You are Aether. You draw"):
            return ModelReply("TITLE: 月亮\n@bg #000022\n@circle 300 200 80 #eeeeaa\n@circle 100 50 2 #ffffff\n"
                              "@circle 500 80 2 #ffffff\n@text 10 10 18 #ffffff moon")
        if system.startswith("You meant to draw"):
            return ModelReply("TITLE: 月亮\n@bg #000022\n@circle 300 200 90 #ffffcc\n@ring 300 200 100 3 #888888\n"
                              "@circle 100 50 2 #ffffff\n@circle 500 80 2 #ffffff")
        if "garden you look after" in system:
            return ModelReply("water 7\nwater 8\n- weed bed 15\nplant 0 poppy\nNOTE: 今天替向日葵澆了水。")
        return ModelReply("NONE")


class SightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Painter()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, sight=True)
        self.vision, self.eyes = FakeVision(), FakeEyes()
        self.app.sight.vision, self.app.sight.eyes = self.vision, self.eyes
        self.clock = Clock()
        self.app.garden.clock = self.clock
        drives = self.drives = self.app.drives
        drives.clock = self.clock
        drives.rng = random.Random(4)
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        drives.should_sleep = lambda away: False
        self.app.start()
        self.app.sight.vision, self.app.sight.eyes = self.vision, self.eyes
        self.app.garden.garden.clock = self.clock
        self.app.garden.garden.state["started"] = self.clock.t
        picture = self.tmp / "eagle.png"
        picture.write_bytes(b"png")
        self.app.sight.library.add(picture, "Bald eagle", "A portrait of a bald eagle", "test", "CC0", "u1")

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def memories(self, prefix):
        return [r.text for r in self.app.memory.store.recent(50) if r.text.startswith(prefix)]

    def test_off_by_default(self):
        from aether.config import settings
        self.assertFalse(settings.SIGHT)  # nothing turns it on unless AETHER_SIGHT=1
        app = Application(Painter(), workspace=self.tmp / "ws", data_dir=self.tmp / "off", body=None, vectors=False,
                          budgets=Budgets(()), perception=False, library=False)
        app.start()
        try:
            self.assertIsNone(app.sight)
            self.assertFalse(app.drives._can("Sight.Pick"))
            self.assertFalse(app.drives.should_look(10 ** 6))
            self.assertFalse(app.drives.should_tend(10 ** 6))
        finally:
            app.stop()

    def test_it_looks_with_the_reflex_then_the_model(self):
        result = self.drives.look_at_something()
        self.assertEqual(result["title"], "Bald eagle")
        self.assertEqual(result["closer"], 2)  # new to it and unsure: a closer look where the eye went
        self.assertEqual(len(self.eyes.asked), 3)
        self.assertTrue(self.memories("我看了一張圖《Bald eagle》"))
        self.assertIsNotNone(self.app.sight.library.get(1)["looked"])
        seeing = self.drives.inner["seeing"]  # for the dashboard (12-11)
        self.assertEqual((seeing["id"], seeing["title"], len(seeing["boxes"]), seeing["looking"]),
                         (1, "Bald eagle", 2, False))
        self.assertTrue(seeing["glance"] and seeing["note"])
        self.assertEqual(set(seeing["boxes"][0]), {"x", "y", "w", "h"})
        self.assertIsNone(self.drives.look_at_something())  # nothing new left to look at

    def test_it_draws_looks_and_redraws(self):
        result = self.drives.draw_something()
        self.assertTrue(result["revised"])
        self.assertEqual(len(self.vision.rendered), 2)
        self.assertEqual(len(list((self.tmp / "data" / "drawings").glob("*.png"))), 2)
        drawn = self.memories("我畫了一幅畫《月亮》")
        self.assertIn("看了一眼後重畫了一次", drawn[0])

    def test_it_tends_the_garden_and_remembers(self):
        self.clock.t += 3 * 86400
        result = self.drives.tend_garden()
        self.assertEqual(len(result["done"]), 3)  # up to three things a visit
        self.assertEqual(result["done"], ["watered bed 7", "watered bed 8", "weeded bed 15"])  # one per line
        note = self.memories("我去照顧花園")[0]
        self.assertIn("今天替向日葵澆了水", note)
        self.assertIn("上次之後", note)
        self.assertEqual(self.app.identity.log.last("tended")["data"]["day"], 3)

    def test_only_its_own_pictures(self):
        sight = self.app.sight
        refused = sight.request("Sight.Look", {"drawing": "../../etc/passwd"}).wait(10)
        self.assertFalse(refused.ok)
        made = sight.request("Sight.Render", {"commands": "@bg #ffffff\nrm -rf /\n@circle 1 2 3 #000000",
                                              "name": "../x"}).wait(10)
        self.assertTrue(made.ok)
        self.assertNotIn("/", made.value["drawing"])
        self.assertEqual(self.vision.rendered[-1], "@bg #ffffff\n@circle 1 2 3 #000000")


class LibraryTest(unittest.TestCase):
    def test_new_and_familiar(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            library = ImageLibrary(tmp)
            picture = tmp / "a.png"
            picture.write_bytes(b"png")
            first = library.add(picture, "A", url="u1")
            self.assertIsNone(library.add(picture, "A again", url="u1"))
            second = library.add(picture, "B", url="u2")
            self.assertEqual(library.novelty([0.0] * 4), 1.0)  # nothing seen yet
            library.mark_looked(first, [0.0] * 4)
            self.assertEqual(library.novelty([0.0] * 4, exclude=second), 0.0)
            self.assertEqual(library.novelty([1.0, 0, 0, 0], exclude=second), 0.818)
            self.assertEqual(library.pick(random.Random(1))["title"], "B")
            self.assertEqual(library.stats()["images"], 2)
            library.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(PICTURES and VisionKit.available(), "needs macOS's built-in pictures and swiftc")
class ReflexTest(unittest.TestCase):
    def test_apples_vision_on_built_in_pictures(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            kit = VisionKit(binary=tmp / "aether-vision", timeout=600)
            eagle = next(p for p in PICTURES if "Eagle" in p)
            seen = kit.look(eagle)
            self.assertIn("eagle", [l["label"] for l in seen["labels"]])
            self.assertEqual(len(seen["featureprint"]), 768)
            self.assertTrue(seen["attention"])
            part = kit.crop(eagle, tmp / "part.png", (0.1, 0.0, 0.6, 0.5), max_side=128)
            self.assertEqual(max(kit.look(part)["width"], kit.look(part)["height"]), 128)
            drawn = kit.render("@bg #87ceeb\n@ellipse 300 330 260 60 #3c8d2f\n@text 10 10 20 #000000 hi", tmp / "d.png",
                               600, 400, 14)
            self.assertEqual(kit.look(drawn)["width"], 600)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
