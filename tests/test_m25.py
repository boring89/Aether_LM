"""M25 Lineage: a genome, children with their own identity and a signed birth, and selection from outside."""

import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.identity.keys import KeyPair
from aether.identity.lifelog import LifeLog
from aether.lineage import MAX_CHILDREN, LineageError, adopt, genome, life, lineage, spawn, verify_birth
from aether.security import Budgets

SLUGGISH = {**genome.default(), "idle_before_reflecting": 7200.0, "idle_before_sleep": 4 * 3600.0,
            "rest_halflife_h": 36.0}


class Echo:
    def chat(self, messages, tools=None):
        return ModelReply("ok")


def aether(data: Path) -> Application:
    (data.parent / "ws").mkdir(exist_ok=True)
    return Application(Echo(), workspace=data.parent / "ws", data_dir=data, body=None, vectors=False,
                       budgets=Budgets(()), perception=False)


class GenomeTest(unittest.TestCase):
    def test_mutation_stays_in_bounds_and_is_repeatable(self):
        g = genome.default()
        for seed in range(30):
            child = genome.mutate(g, random.Random(seed), rate=1.5)
            for name, (_, lo, hi, whole) in genome.TRAITS.items():
                self.assertTrue(lo <= child[name] <= hi, (name, child[name]))
                self.assertEqual(isinstance(child[name], int), whole)
        self.assertEqual(genome.mutate(g, random.Random(7)), genome.mutate(g, random.Random(7)))
        self.assertNotEqual(genome.mutate(g, random.Random(7)), g)

    def test_a_genome_file_is_data_and_cannot_carry_anything_else(self):
        cleaned = genome.clean({"social_halflife_h": 1e9, "dreams_per_sleep": "many", "policy": "allow *",
                                "rest_halflife_h": float("nan"), "risk": 0})
        self.assertEqual(set(cleaned), set(genome.TRAITS))
        self.assertEqual(cleaned["social_halflife_h"], 48.0)
        self.assertEqual(cleaned["dreams_per_sleep"], 2)
        self.assertEqual(cleaned["rest_halflife_h"], 16.0)
        with tempfile.TemporaryDirectory() as tmp:
            genome.path(Path(tmp)).parent.mkdir(parents=True)
            genome.path(Path(tmp)).write_text("not json")
            self.assertEqual(genome.load(Path(tmp)), genome.default())

    def test_the_genome_only_holds_temperament(self):
        for trait in genome.TRAITS:
            self.assertNotRegex(trait, r"polic|risk|secur|approv|allow|budget|govern")


class FamilyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.parent = self.tmp / "parent" / "data"
        self.parent.parent.mkdir()
        with aether(self.parent) as app:
            app.memory.store.store("The user's cat is called Miso.", kind="fact")
            app.drives._save()
            self.parent_id = app.identity.keys.id

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def child_dir(self, name="child"):
        (self.tmp / name).mkdir()
        return self.tmp / name / "data"


class BirthTest(FamilyCase):
    def test_a_child_is_a_new_aether_with_the_parents_memories_and_a_signed_birth(self):
        target = self.child_dir()
        born = spawn(self.parent, target, rng=random.Random(3))
        self.assertNotEqual(born["id"], self.parent_id)
        self.assertEqual((born["parent"], born["generation"]), (self.parent_id, 1))
        self.assertTrue(born["mutations"])
        self.assertEqual(verify_birth(target), (True, f"generation 1, child of {self.parent_id}"))
        self.assertTrue(verify_birth(target, KeyPair(self.parent / "identity").public)[0])
        self.assertFalse((target / "mind" / "drives.json").exists())      # its own day, its own needs
        self.assertFalse((target / "conversation.db").exists())
        self.assertEqual(oct((target / "identity" / "key.json").stat().st_mode & 0o777), "0o600")
        parent_log = LifeLog(self.parent / "identity" / "lifelog.jsonl", KeyPair(self.parent / "identity"))
        self.assertTrue(parent_log.verify()[0])
        self.assertEqual(parent_log.last("offspring")["data"]["child"], born["id"])
        self.assertEqual(lineage(self.parent)["children"], [born["id"]])

        with aether(target) as child:
            self.assertEqual(child.identity.keys.id, born["id"])
            self.assertEqual(child.drives.genome, born["genome"])
            self.assertIn("Miso", child.memory.store.search("cat", limit=3)[0].text)
            self.assertIn("You are generation 1, a child of", child.identity.prompt())
            self.assertTrue(child.identity.log.verify()[0])
        with aether(self.parent) as parent:
            self.assertEqual(parent.identity.keys.id, self.parent_id)
            self.assertIn("You have 1 child.", parent.identity.prompt())

    def test_a_grandchild_is_generation_two(self):
        first = self.child_dir("a")
        spawn(self.parent, first, rng=random.Random(1))
        second = self.child_dir("b")
        born = spawn(first, second, rng=random.Random(2))
        self.assertEqual(born["generation"], 2)
        self.assertTrue(verify_birth(second)[0])

    def test_a_forged_parentage_is_noticed(self):
        target = self.child_dir()
        spawn(self.parent, target, rng=random.Random(3))
        stranger = KeyPair(self.tmp / "stranger")
        ok, why = verify_birth(target, stranger.public)
        self.assertFalse(ok)
        self.assertIn("not the parent named", why)
        log = target / "identity" / "lifelog.jsonl"
        lines = log.read_text().splitlines()
        genesis = json.loads(lines[0])
        genesis["data"]["genome"]["dreams_per_sleep"] = 5  # a "better" genome than the parent certified
        log.write_text("\n".join([json.dumps(genesis), *lines[1:]]) + "\n")
        self.assertFalse(verify_birth(target)[0])

    def test_the_target_must_be_empty_and_children_are_limited(self):
        target = self.child_dir()
        spawn(self.parent, target, rng=random.Random(3))
        with self.assertRaises(LineageError):
            spawn(self.parent, target)
        for i in range(MAX_CHILDREN - 1):
            spawn(self.parent, self.child_dir(f"c{i}"), rng=random.Random(i))
        with self.assertRaisesRegex(LineageError, "limit"):
            spawn(self.parent, self.child_dir("one-too-many"))
        self.assertFalse((self.tmp / "one-too-many" / "data").exists())

    def test_aether_itself_cannot_spawn(self):
        with aether(self.parent) as app:
            names = [c.name for c in app.lm.capabilities()] + [c.name for c in app.drives.capabilities()]
        self.assertFalse([n for n in names if "spawn" in n.lower() or "lineage" in n.lower()])

    def test_adopting_a_genome_is_signed_into_the_life(self):
        after = adopt(self.parent, SLUGGISH, source="test")
        self.assertEqual(after["rest_halflife_h"], 36.0)
        log = LifeLog(self.parent / "identity" / "lifelog.jsonl", KeyPair(self.parent / "identity"))
        self.assertIn("rest_halflife_h", log.last("genome_adopted")["data"]["changes"])
        with aether(self.parent) as app:
            self.assertEqual(app.drives.rest_halflife_h, 36.0)


class FitnessTest(unittest.TestCase):
    def test_a_life_is_repeatable_and_scored_from_outside(self):
        one, again = life(genome.default(), 5, hours=48), life(genome.default(), 5, hours=48)
        self.assertEqual(one, again)
        self.assertEqual(set(one["parts"]), {"learning", "rested", "interrupted", "tired", "cost"})

    def test_a_sluggish_temperament_scores_lower(self):
        self.assertLess(life(SLUGGISH, 5, hours=48)["fitness"], life(genome.default(), 5, hours=48)["fitness"])

    def test_not_missing_anyone_is_not_rewarded(self):
        """Breeding a need away must not pay: fitness never reads the mood."""
        numb = {**genome.default(), "social_halflife_h": 48.0, "away_before_note": 48 * 3600.0}
        self.assertLessEqual(life(numb, 5, hours=48)["fitness"], life(genome.default(), 5, hours=48)["fitness"] + 0.02)


if __name__ == "__main__":
    unittest.main()
