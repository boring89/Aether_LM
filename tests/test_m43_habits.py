"""M43 S5: body habits in the Spine, learned from her world commands, used only when her answer is unclear."""

from __future__ import annotations

import json
import unittest

from aether.spine.habits import Habits, key, kind_of

import test_m45_visit


class HabitsTest(unittest.TestCase):
    def test_targets_are_kinds(self):
        self.assertEqual(kind_of("apple-2"), "apple")
        self.assertEqual(key("go_to", "oak-tree"), "go_to:oak-tree")
        self.assertEqual(key("look_around"), "look_around")

    def test_suggests_only_what_she_chose_often_after_the_same_action(self):
        h = Habits()
        offered = [{"action": "go_to", "target": "apple-1", "says": "walk to the apple"},
                   {"action": "look_around", "says": "look around"}]
        h.learn("get_up", "go_to", "apple-2")
        self.assertIsNone(h.suggest("get_up", offered))  # seen once
        h.learn("get_up", "go_to", "apple-3")
        self.assertEqual(h.suggest("get_up", offered)["target"], "apple-1")  # an apple, any apple
        self.assertIsNone(h.suggest("look_back", offered))  # never seen after that

    def test_never_moves_things_or_speaks(self):
        h = Habits()
        for _ in range(5):
            h.learn("start", "pick_up", "apple-1")
            h.learn("start", "name", "")
        offered = [{"action": "pick_up", "target": "apple-1"}, {"action": "name", "words": "name"}]
        self.assertIsNone(h.suggest("start", offered))

    def test_a_rare_choice_is_not_a_habit(self):
        h = Habits()
        for _ in range(2):
            h.learn("start", "look_around")
        for _ in range(4):
            h.learn("start", "pick_up", "basket")
        self.assertIsNone(h.suggest("start", [{"action": "look_around"}]))  # 2 of 6 is below the share


class HabitVisitTest(unittest.TestCase):
    make = test_m45_visit.VisitTest.make
    tearDown = test_m45_visit.VisitTest.tearDown
    ask = test_m45_visit.VisitTest.ask

    def first_menu(self):
        self.make(["!no idea"])
        self.drives.visit_world()
        return self.model.seen[0]

    def test_her_commands_teach_and_an_unclear_answer_gets_her_habit(self):
        menu = self.first_menu()
        self.app.stop()
        wish = next(w for w in ("look around", "get up", "walk to") if w in menu.lower())
        self.make([wish, "!hmm", "!still nothing"])
        spine = self.app.spine
        act = {"look around": "look_around", "get up": "get_up"}.get(wish, "go_to")
        for _ in range(2):  # she has twice looked around again after looking around
            self.ask("Spine.Learn", {"prev": act, "action": "look_around"})
        result = self.drives.visit_world()
        self.assertIsNotNone(result)
        counts = json.loads((spine.folder / "habits.json").read_text())["counts"]
        self.assertEqual(sum(counts["start"].values()), 1)  # her own first command was counted, not the habit's
        last = self.drives.inner["world"]["last"]
        self.assertEqual(self.app.identity.log.last("world")["data"]["habit"], result["habit"])
        self.assertEqual(result["habit"], 1)  # once; a second unclear answer ends the visit
        self.assertTrue(any(d.startswith("your habit, not you:") for d in last["did"]))
        self.assertIn("your habit did this", self.model.seen[2])  # she is told, in the next turn
        logged = [json.loads(l) for l in (spine.folder / "habit_log.jsonl").read_text().splitlines()]
        self.assertEqual([e["by"] for e in logged], ["habit"])


if __name__ == "__main__":
    unittest.main()
