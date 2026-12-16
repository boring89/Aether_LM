"""M31: the knowledge map. Concepts and links of what Aether met, sorted in its sleep."""

from __future__ import annotations

import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.knowledge import KnowledgeMap, key_of, parse_map
from aether.security import Budgets


class MapTest(unittest.TestCase):
    def test_spellings_of_one_concept_are_one(self):
        self.assertEqual(key_of("心輸出量 (cardiac output)"), key_of("《心輸出量》"))
        self.assertEqual(key_of("Frank–Starling"), "frank–starling")
        m = KnowledgeMap(":memory:", clock=lambda: 100.0)
        first = m.add("read", "프랑크-스탈링 법칙", ["法蘭克-史塔林定律", "心輸出量 (cardiac output)", "心肌"],
                      [("法蘭克-史塔林定律", "解釋", "心輸出量"), ("心肌", "收縮產生", "心輸出量")])
        self.assertEqual(first, {"concepts": 3, "links": 2})
        again = m.add("read", "Heart", ["心輸出量", "心臟"], [("心輸出量", "解釋", "法蘭克-史塔林定律")])
        self.assertEqual(again, {"concepts": 1, "links": 0})  # the same link, either way round, counts up
        about = m.about("你知道心輸出量嗎？")
        self.assertEqual(about[0]["name"], "心輸出量 (cardiac output)")
        self.assertEqual({l["name"] for l in about[0]["links"]}, {"法蘭克-史塔林定律", "心肌"})
        self.assertEqual(about[0]["links"][0]["count"], 2)
        self.assertEqual({s["title"] for s in about[0]["from"]}, {"프랑크-스탈링 법칙", "Heart"})
        self.assertEqual(m.stats(), {"concepts": 4, "links": 2, "things": 2})
        graph = m.graph()
        self.assertEqual(graph["nodes"][0]["name"], "心輸出量 (cardiac output)")  # the best connected first
        self.assertEqual(len(graph["edges"]), 2)
        self.assertEqual(m.about("量子力學"), [])

    def test_the_models_answer_is_read_forgivingly(self):
        reply = ("Here you go:\n1: 法蘭克-史塔林定律; 心輸出量、心肌\n- 2. 克洛德科, 波蘭\n7: out of range\n"
                 "LINK: 法蘭克-史塔林定律 | 解釋 | 心輸出量\nLINK: 波蘭｜包含｜克洛德科\nLINK: 心肌 | 是 | 心肌\n"
                 "LINK: broken line")
        concepts, links = parse_map(reply, 2)
        self.assertEqual(concepts, {1: ["法蘭克-史塔林定律", "心輸出量", "心肌"], 2: ["克洛德科", "波蘭"]})
        self.assertEqual(links, [("法蘭克-史塔林定律", "解釋", "心輸出量"), ("波蘭", "包含", "克洛德科")])


class Sleeper:
    """The model: names concepts while asleep, dreams, and answers chat."""

    def __init__(self):
        self.asked = []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.asked.append(system[:40])
        if "sorting what you met" in system:
            return ModelReply("1: 法蘭克-史塔林定律; 心輸出量\n2: 克洛德科; 黃昏街景\n"
                              "LINK: 法蘭克-史塔林定律 | 解釋 | 心輸出量\nLINK: 克洛德科 | 有 | 黃昏街景")
        if system.startswith("You are Aether, asleep. Dreaming"):
            return ModelReply("DREAM: a heart in a lit street.\nINSIGHT: both keep a rhythm.")
        return ModelReply("我在讀法蘭克-史塔林定律時遇過它。")


class Clock:
    def __init__(self):
        self.t = 3_000_000.0

    def __call__(self):
        return self.t


class KnowingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Sleeper()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, knowledge=True)
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.clock = self.clock
        drives.rng = random.Random(3)
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_what_it_met_goes_on_the_map_in_its_sleep(self):
        self.drives._met("read", "프랑크-스탈링 법칙", "心臟拉得越長，收縮越有力。")
        self.drives._met("looked", "2014 Kłodzko", "黃昏的街道。")
        self.assertEqual(len(self.drives.inner["to_map"]), 2)
        self.assertFalse(any("sorting" in a for a in self.model.asked))  # nothing while awake
        self.drives.fall_asleep()
        self.assertIn("map", self.drives.inner["asleep"]["steps"])
        while self.drives.inner["asleep"]:
            self.drives.sleep_step()
        self.assertEqual(self.drives.inner["to_map"], [])
        self.assertEqual(self.app.knowledge.map.stats(), {"concepts": 4, "links": 2, "things": 2})
        about = self.app.knowledge.map.about("克洛德科")[0]
        self.assertEqual((about["links"][0]["name"], about["from"][0]["kind"]), ("黃昏街景", "looked"))
        self.assertIn("put 2 things on my knowledge map (4 new concepts, 2 new links)",
                      self.drives.inner["doings"][-1][1])

    def test_the_map_step_repeats_while_things_wait_up_to_five_batches(self):
        # 12-16: a longer sleep. One batch of 8 a sleep left four fifths of a day's things unmapped
        for i in range(19):
            self.drives._met("read", f"Book {i}", "心臟拉得越長，收縮越有力。")
        self.drives.fall_asleep()
        self.assertEqual(self.drives.inner["asleep"]["steps"].count("dream"), 3)
        steps = []
        while self.drives.inner["asleep"]:
            steps.append(self.drives.sleep_step())
        self.assertEqual(steps.count("map"), 3)  # 8 + 8 + 3
        self.assertEqual(steps.count("dream"), 3)
        self.assertEqual(self.drives.inner["to_map"], [])
        self.assertIn("put 6 things on my knowledge map", self.drives.inner["doings"][-1][1])  # 2 named a batch

    def test_the_map_step_stops_at_its_limit_and_the_rest_waits(self):
        self.drives.map_rounds = 2
        for i in range(19):
            self.drives._met("read", f"Book {i}", "x")
        self.drives.fall_asleep()
        steps = []
        while self.drives.inner["asleep"]:
            steps.append(self.drives.sleep_step())
        self.assertEqual(steps.count("map"), 2)
        self.assertEqual(len(self.drives.inner["to_map"]), 3)

    def test_a_sleep_with_nothing_new_has_no_map_step(self):
        self.drives.fall_asleep()
        self.assertNotIn("map", self.drives.inner["asleep"]["steps"])

    def test_asked_what_it_knows_it_is_told_its_map(self):
        self.app.knowledge.map.add("read", "프랑크-스탈링 법칙", ["法蘭克-史塔林定律", "心輸出量"],
                                   [("法蘭克-史塔林定律", "解釋", "心輸出量")])
        context = self.app.lm._on_record("你知道法蘭克-史塔林定律嗎？") if hasattr(self.app.lm, "_on_record") else ""
        self.assertIn("knowledge map", context)
        self.assertIn("解釋 心輸出量", context)
        self.assertIn("read «프랑크-스탈링 법칙»", context)

    def test_off_with_the_flag(self):
        app = Application(Sleeper(), workspace=self.tmp / "ws", data_dir=self.tmp / "off", body=None,
                          vectors=False, budgets=Budgets(()), perception=False, library=False, knowledge=False)
        app.start()
        try:
            self.assertIsNone(app.knowledge)
            app.drives._met("read", "x", "y")
            self.assertEqual(app.drives.inner["to_map"], [])
        finally:
            app.stop()


if __name__ == "__main__":
    unittest.main()
