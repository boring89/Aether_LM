"""M48: a world that changes: seasons, breaking, making, planting, watering and growing, with the world faked."""

from __future__ import annotations

import random
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.world import render
from aether.world.bridge import WorldBridge, WorldRefused
from aether.world.fake import FakeWorld
from aether.world.rules import DAY, light, load_definition, phase, temperature

from test_m45_visit import VisitTest
from test_m45_world import Clock, agent, world

WORLD_DAY = DAY / 12  # real seconds


def says(observation):
    return [a["says"] for a in observation["actions"]]


def do(bridge, observation, text):
    """Act by what the menu says, as the model does."""
    action = [a for a in observation["actions"] if a["says"] == text]
    assert action, f"{text!r} not offered among {says(observation)}"
    return bridge.act(action[0]["action"], action[0].get("target"), action[0].get("where"))


def at(w, x, z):
    w.rules.body["at"] = [float(x), float(z)]


class SeasonsTest(unittest.TestCase):
    def test_the_year_turns(self):
        w, clock = world()
        d = w.definition
        names = []
        for season in range(5):
            t = w.rules.time(clock.now + season * d["season_days"] * WORLD_DAY)
            names.append((t["season"], t["season_day"], t["year"]))
        self.assertEqual(names, [("spring", 1, 1), ("summer", 1, 1), ("autumn", 1, 1), ("winter", 1, 1),
                                 ("spring", 1, 2)])
        clock.now += d["season_days"] * WORLD_DAY
        w.tick()
        event = [e for e in w.events if e["kind"] == "season"][0]
        self.assertEqual((event["text"], event["data"]["season"]), ("summer has come", "summer"))

    def test_days_are_longer_in_summer_and_winter_is_cold(self):
        self.assertEqual((phase(5.5, 5, 20), phase(5.5, 7, 17)), ("dawn", "night"))
        self.assertEqual((phase(18.5, 5, 20), phase(18.5, 7, 17)), ("day", "dusk"))
        self.assertGreater(light(17.5, "clear", 5, 20), 0.5)
        self.assertEqual(light(17.5, "clear", 7, 17), 0.05)
        self.assertLess(temperature(12, "snow", -13), 5)
        self.assertGreater(temperature(12, "clear", 6), 20)

    def test_it_snows_only_in_winter(self):
        w, clock = world()
        r, d = w.rules, w.definition
        per_season = int(d["season_days"] * 24 / d["weather_hours"])
        kinds = [{r.spell_kind(i * per_season + k) for k in range(per_season)} for i in range(4)]
        self.assertIn("snow", kinds[3])
        for other in kinds[:3]:
            self.assertNotIn("snow", other)
        self.assertNotIn("fog", kinds[1])  # summer

    def test_what_she_reads(self):
        w, clock = world()
        clock.now += 20 * WORLD_DAY + 300
        text = render.describe(agent(w).observe())
        self.assertIn("Winter, day 3 of 6, year 1.", text)


class HandsTest(unittest.TestCase):
    def setUp(self):
        self.w, self.clock = world()
        self.b = agent(self.w)

    def test_an_apple_is_split_for_its_seeds(self):
        at(self.w, 6.8, 10.5)
        o = self.b.act("pick_up", "apple-1")["observation"]
        self.assertIn("split a red apple open for its seeds", says(o))
        r = do(self.b, o, "split a red apple open for its seeds")
        self.assertEqual(r["result"]["text"], "a red apple is now an apple seed and an apple seed, on the ground")
        o = r["observation"]
        self.assertIsNone(o["self"]["holding"])
        self.assertNotIn("apple-1", self.w.rules.objects)
        self.assertEqual([n["id"] for n in o["near"] if n["kind"] == "seed"], ["seed-100", "seed-101"])
        self.assertIn("pick up an apple seed", says(o))
        event = [e for e in self.w.events if e["kind"] == "break"][0]
        self.assertEqual((event["actor"], event["data"]["into"]), ("aether", ["seed-100", "seed-101"]))

    def test_what_does_not_break(self):
        at(self.w, -7, 4)
        o = self.b.act("pick_up", "stone-1")["observation"]
        self.assertFalse([s for s in says(o) if "break" in s or "split" in s])
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("break", "stone-1")
        self.assertEqual(cm.exception.code, "NOT_BREAKABLE")
        self.b.act("place", "stone-1", "here")
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("break")
        self.assertEqual(cm.exception.code, "NOT_HOLDING")

    def test_a_hammer_and_a_cairn_are_made(self):
        r = self.w.rules
        r.objects["stick"]["at"] = [-7.5, 4.5]
        r.objects["stone-2"]["at"] = [-7.0, 5.2]
        at(self.w, -7, 4)
        o = self.b.act("pick_up", "stick")["observation"]
        self.assertIn("make a stone hammer from a long stick and a smooth white stone", says(o))
        made = do(self.b, o, "make a stone hammer from a long stick and a dark round stone")
        self.assertIn("you made a stone hammer", made["result"]["text"])
        self.assertEqual(r.objects["hammer-100"]["at"], [-7.0, 5.2])  # where the stone was
        self.assertNotIn("stick", r.objects)
        self.assertNotIn("stone-2", r.objects)
        # the recipe works whichever of the two is in the hand; a cairn is a place to put something
        r.objects["stone-3"] = dict(r.objects["stone-1"], id="stone-3", at=[-6.5, 4.0])
        o = self.b.act("pick_up", "stone-1")["observation"]
        o = do(self.b, o, "make a small cairn from a smooth white stone and a smooth white stone")["observation"]
        cairn = [n for n in o["near"] if n["kind"] == "cairn"][0]
        self.assertEqual(cairn["holds"], [])
        self.b.act("pick_up", "hammer-100")
        self.assertEqual(self.b.act("place", "hammer-100", cairn["id"])["observation"]["near"][0]["holds"], ["hammer-100"])
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("pick_up", cairn["id"])
        self.assertEqual(cm.exception.code, "NOT_PORTABLE")

    def test_no_recipe(self):
        at(self.w, -1.5, 1.5)
        self.w.rules.objects["stick"]["at"] = [-1.0, 1.0]
        o = self.b.act("pick_up", "stick")["observation"]
        self.assertFalse([s for s in says(o) if s.startswith("make")])
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("make", "stick", "basket")
        self.assertEqual(cm.exception.code, "NO_RECIPE")
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("make", "stick", "stone-1")
        self.assertEqual(cm.exception.code, "NOT_VISIBLE" if self.w.rules.sight(self.clock.now) < 6.5 else "TOO_FAR")


class GrowingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.w, self.clock = world(self.tmp)
        self.b = agent(self.w)
        at(self.w, 6.8, 10.5)
        o = self.b.act("pick_up", "apple-1")["observation"]
        do(self.b, o, "split a red apple open for its seeds")
        self.b.act("go_to", "meadow")
        self.b.wait(60)
        at(self.w, 2, 2)
        self.w.rules.objects["seed-100"]["at"] = [2.0, 2.3]
        self.w.rules.objects["seed-101"]["at"] = [2.3, 2.3]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plant(self):
        o = self.b.act("pick_up", "seed-100")["observation"]
        r = do(self.b, o, "plant an apple seed here")
        return [n for n in r["observation"]["near"] if n["kind"] == "plant"][0]["id"]

    def test_planting(self):
        pid = self.plant()
        p = self.w.rules.objects[pid]
        self.assertEqual((p["name"], p["portable"], p["plant"]["species"]), ("a planted apple seed", False, "apple-tree"))
        self.assertNotIn("seed-100", self.w.rules.objects)
        # not on top of another plant, not in the pond, and only seeds
        o = self.b.act("pick_up", "seed-101")["observation"]
        self.assertNotIn("plant an apple seed here", says(o))
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("plant", "seed-101")
        self.assertEqual(cm.exception.code, "NO_ROOM")
        at(self.w, -10, 8)
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("plant")
        self.assertIn("under water", cm.exception.message)
        self.b.act("place", "seed-101", "here")
        self.w.rules.objects["stone-1"]["at"] = [-10.0, 8.2]
        self.b.act("pick_up", "stone-1")
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("plant")
        self.assertEqual(cm.exception.code, "NOT_PLANTABLE")

    def test_water_from_the_pond(self):
        pid = self.plant()
        r = self.w.rules
        r.objects["cup"].update(at=[2.0, 2.5], **{"in": None})
        o = self.b.act("pick_up", "cup")["observation"]
        self.assertFalse([s for s in says(o) if "fill" in s or "water" in s])  # empty, and no pond here
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("water", "cup", pid)
        self.assertEqual(cm.exception.code, "NO_WATER")
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("fill")
        self.assertEqual(cm.exception.code, "TOO_FAR")
        at(self.w, -5, 6)
        o = do(self.b, self.b.observe(), "fill a clay cup with water from the pond")["observation"]
        self.assertTrue(o["self"]["holding"]["water"])
        self.assertIn("You are holding a clay cup (full of water).", render.describe(o))
        self.assertIn("full of water", self.b.act("look_at", "cup")["result"]["text"])
        at(self.w, 2, 2)
        self.assertIn("the soil around it is dry", self.b.act("look_at", pid)["result"]["text"])
        o = do(self.b, self.b.observe(), "water a planted apple seed from a clay cup")["observation"]
        self.assertFalse(o["self"]["holding"]["water"])
        self.assertIn("the soil around it is moist", self.b.act("look_at", pid)["result"]["text"])
        with self.assertRaises(WorldRefused) as cm:
            self.b.act("water", "cup", "oak-tree")
        self.assertEqual(cm.exception.code, "NO_WATER")

    def growth(self, pid):
        return self.w.rules.objects[pid]["plant"]["growth"]

    def test_it_grows_while_she_is_away_and_faster_when_wet(self):
        r = self.w.rules
        r.spell_kind = lambda spell: "clear"  # no rain: only her water counts
        pid = self.plant()
        self.b.close()
        self.clock.now += 2 * WORLD_DAY + 1.0  # a moment over: she planted a millisecond after the world began
        self.w.tick()
        self.assertAlmostEqual(self.growth(pid), 0.5, places=2)  # two dry spring days at a quarter rate
        self.assertEqual(r.objects[pid]["name"], "an apple sprout")
        grew = [e for e in self.w.events if e["kind"] == "grow"]
        self.assertEqual(grew[0]["text"], "a planted apple seed has grown into an apple sprout")
        r.objects[pid]["plant"]["moist_until"] = r.world_seconds(self.clock.now) + DAY
        self.clock.now += 2 * WORLD_DAY
        self.w.tick()
        self.assertAlmostEqual(self.growth(pid), 0.5 + 1.0 + 0.25, delta=0.2)  # a wet day, then a dry one (by spells)

    def test_rain_waters_and_winter_stops_it(self):
        pid = self.plant()
        r = self.w.rules
        r.spell_kind = lambda spell: "rain"
        self.clock.now += WORLD_DAY
        self.w.tick()
        first = self.growth(pid)
        self.assertGreater(first, 0.8)
        # jump into winter (day 19 on): nothing grows however wet
        self.clock.now = 1_000_000.0 + 18.2 * WORLD_DAY
        self.w.tick()
        before = self.growth(pid)
        self.clock.now += 3 * WORLD_DAY
        self.w.tick()
        self.assertEqual(self.growth(pid), before)

    def test_a_grown_tree_drops_apples_in_autumn_and_the_world_remembers(self):
        pid = self.plant()
        r = self.w.rules
        r.spell_kind = lambda spell: "rain"
        self.clock.now += 12.5 * WORLD_DAY  # spring and summer, wet throughout: grown by the start of autumn
        self.w.tick()
        tree = r.objects[pid]
        self.assertEqual(tree["name"], "an apple tree")
        self.assertEqual([e["data"]["stage"] for e in self.w.events if e["kind"] == "grow"], [1, 2, 3, 4])
        self.clock.now += 5 * WORLD_DAY
        self.w.tick()
        apples = [o for o in r.objects.values() if o["kind"] == "apple" and o["id"] != "apple-2"]
        self.assertEqual(len(apples), 3)  # one a day, and no more than three lie under it
        self.assertEqual(len({tuple(a["at"]) for a in apples}), 3)
        self.assertIn("an apple fell from an apple tree", [e["text"] for e in self.w.events if e["kind"] == "fruit"])
        at(self.w, tree["at"][0], tree["at"][1] + 1)
        self.assertIn("pick up an apple", says(self.b.observe()))
        # a restart keeps the tree, the apples, the counters, and what was grown
        self.w.close()
        w2 = FakeWorld(data_dir=self.tmp, clock=self.clock, sleep=self.clock.sleep)
        self.assertEqual(w2.rules.objects[pid]["plant"], tree["plant"])
        self.assertEqual(w2.rules.made, r.made)
        self.assertEqual(w2.rules.state(), r.state())

    def test_a_long_absence_is_caught_up_in_one_tick(self):
        pid = self.plant()
        self.w.close()
        self.clock.now += 60 * WORLD_DAY  # five real days down
        w2 = FakeWorld(data_dir=self.tmp, clock=self.clock, sleep=self.clock.sleep)
        self.assertGreater(w2.rules.objects[pid]["plant"]["growth"], 5)
        kinds = [e["kind"] for e in w2.events]
        self.assertEqual(kinds[0], "start")  # then what happened meanwhile, in order
        self.assertGreaterEqual(kinds.count("grow"), 3)
        self.assertEqual(w2.rules.grown, w2.rules.world_seconds(self.clock.now))

    def test_an_old_state_is_set_aside(self):
        self.w.close()
        state = self.tmp / "state.json"
        state.write_text(re.sub(r'"version": \d+', '"version": 1', state.read_text()))
        w2 = FakeWorld(data_dir=self.tmp, clock=self.clock, sleep=self.clock.sleep)
        self.assertIn("apple-1", w2.rules.objects)
        self.assertTrue((self.tmp / "state.old.json").exists())


class GardenerVisitTest(unittest.TestCase):
    """A scripted model does the whole thing through the menu: seeds, planting, water."""

    make = VisitTest.make
    tearDown = VisitTest.tearDown

    def test_she_plants_a_seed_and_waters_it(self):
        self.make(["walk to the old oak", "pick up a red apple", "split a red apple open", "pick up an apple seed",
                   "plant an apple seed here", "walk to a clay cup", "pick up a clay cup", "walk to the pond",
                   "fill a clay cup", "walk to a planted apple seed", "water a planted apple seed"])
        self.fake.rules.objects["cup"].update(at=[4.0, 8.0], **{"in": None})
        self.fake.rules.d = dict(self.fake.rules.d, sight_night=40, sight_day=40)  # whatever the hour and weather
        self.drives.world_steps = 13
        self.drives.rng = random.Random(1)
        result = self.drives.visit_world()
        self.assertEqual(result["steps"], 12)
        plant = self.fake.rules.plants()[0]
        self.assertGreater(plant["plant"]["moist_until"], self.fake.rules.world_seconds(self.clock.now))
        self.assertEqual([e["kind"] for e in self.fake.events if e["kind"] in ("break", "plant", "fill", "water")],
                         ["break", "plant", "fill", "water"])
        self.assertIn("you planted an apple seed in the ground in front of you", self.model.note_prompt)
        for shown in self.model.seen:  # the menu stays small and id-free
            menu = [l for l in shown.splitlines() if l.startswith("[")]
            self.assertLessEqual(len(menu), render.MAX_ACTIONS)
            self.assertNotIn("seed-1", shown)


if __name__ == "__main__":
    unittest.main()
