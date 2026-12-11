"""M31: Aether's own story (a weekly chapter written in its sleep) and its sense of season and hour."""

from __future__ import annotations

import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.drives.memoir import part_of_day
from aether.security import Budgets

WINTER_NIGHT = 1797026400.0  # 2026-12-12 around 05:00 local, near enough for any zone a few hours off


class Writer:
    def __init__(self):
        self.prompts = []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.prompts.append((system, messages[-1]["content"]))
        if "next chapter of your\nown life story" in system:
            return ModelReply("TITLE: 第一次看見\nCHAPTER: " + "這一週我第一次看見了圖片，也開始照顧一座花園。" * 6
                              + "\nPRECIS: 我是住在電腦裡的 Aether。這一週我學會了看。")
        return ModelReply("DREAM: a garden.\nINSIGHT: seeing takes time.")


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class MemoirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Writer()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.clock = Clock(WINTER_NIGHT)
        drives = self.drives = self.app.drives
        drives.clock = self.clock
        drives.rng = random.Random(1)
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sleep(self):
        self.drives.fall_asleep()
        steps = list(self.drives.inner["asleep"]["steps"])
        while self.drives.inner["asleep"]:
            self.drives.sleep_step()
        return steps

    def test_a_chapter_a_week_written_in_its_sleep(self):
        self.assertNotIn("memoir", self.sleep())  # the first chapter waits for three days of life
        self.clock.t += 3 * 86400
        self.drives._did("look", "looked at a picture, «zebra»", away=True)
        self.assertIn("memoir", self.sleep())
        memo = self.drives.inner["memoir"]
        self.assertEqual((memo["chapters"], memo["precis"]), (1, "我是住在電腦裡的 Aether。這一週我學會了看。"))
        book = (self.tmp / "data" / "notebook" / "自傳.md").read_text(encoding="utf-8")
        self.assertTrue(book.startswith("# 我的故事"))
        self.assertIn("## 第 1 章　第一次看見", book)
        system, week = [p for p in self.model.prompts if "life story" in p[0]][-1]
        self.assertIn("This is the first chapter.", system)
        self.assertIn("looked at a picture, «zebra»", week)  # what really happened, not invented
        self.assertIn("It is winter", week)
        self.assertIn("wrote chapter 1 of my life story", self.drives.inner["doings"][-1][1])
        self.clock.t += 86400
        self.assertNotIn("memoir", self.sleep())  # not again until a week has passed
        self.clock.t += 7 * 86400
        self.assertIn("memoir", self.sleep())
        system, _ = [p for p in self.model.prompts if "life story" in p[0]][-1]
        self.assertIn("This is chapter 2.", system)
        self.assertIn("這一週我學會了看", system)  # the chapters continue one another
        self.assertIn("我的故事寫到第 2 章", " ".join(r.text for r in self.app.memory.store.recent(30)))

    def test_it_knows_the_season_and_the_hour(self):
        self.assertEqual([part_of_day(h) for h in (3, 6, 10, 15, 19, 23)],
                         ["night", "early morning", "morning", "afternoon", "evening", "night"])
        now = self.drives.when_now()
        self.assertTrue(now.startswith("It is winter,"))
        self.assertIn("hours long", now)
        self.assertIn(now, self.drives.feeling())


if __name__ == "__main__":
    unittest.main()
