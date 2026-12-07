"""M12 — Persistent Memory: Aether keeps and finds its own history over the long term."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from helpers import wait_until
from test_aether_lm import ScriptedModel

from aether.app.application import Application
from aether.components.lm import ModelReply
from aether.components.memory import Memory
from aether.components.memory.component import salience
from aether.components.memory.embed import Embedder
from aether.components.memory.longterm import DAY, MemoryStore, said_by_user

EMBEDDER = Embedder()
HAS_VECTORS = bool(EMBEDDER.embed("hello"))


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class StoreTest(unittest.TestCase):
    def test_upgrades_an_m2_database_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, "
                         "kind TEXT NOT NULL, source TEXT NOT NULL, importance REAL NOT NULL, created REAL NOT NULL, "
                         "access_count INTEGER NOT NULL DEFAULT 0)")
            conn.execute("INSERT INTO memories (text, kind, source, importance, created) VALUES "
                         "('the sky is blue', 'fact', 'x', 0.5, 1.0)")
            conn.commit()
            conn.close()
            store = MemoryStore(path)
            record = store.search("sky blue")[0]
            self.assertEqual((record.tier, record.archived), ("semantic", False))
            store.close()

    def test_decay_and_spaced_repetition(self):
        clock = Clock()
        store = MemoryStore(":memory:", clock=clock)
        episode = store.store("went for a walk", kind="episode", importance=0.3)
        fact = store.store("the sky is blue", kind="fact", importance=0.3)
        clock.now += 60 * DAY
        self.assertLess(episode.retention(clock.now), 0.2)
        self.assertGreater(fact.retention(clock.now), 0.7)  # semantic memory decays ten times slower
        fresh = episode.retention(clock.now)
        store.search("walk")  # recalling strengthens
        self.assertGreater(episode.retention(clock.now), fresh)

    def test_forget_archives_only_faded_unimportant_unrecalled_episodes(self):
        clock = Clock()
        store = MemoryStore(":memory:", clock=clock)
        dull = store.store("checked the weather", kind="episode", importance=0.2)
        vivid = store.store("got married today", kind="episode", importance=0.9)
        recalled = store.store("fixed the printer", kind="episode", importance=0.2)
        fact = store.store("cats purr", kind="fact", importance=0.1)
        store.search("printer")
        clock.now += 120 * DAY
        self.assertEqual(store.forget(), [dull.id])
        self.assertTrue(dull.archived and not vivid.archived and not recalled.archived and not fact.archived)
        self.assertEqual(store.search("weather"), [])
        self.assertEqual(store.search("weather", deep=True)[0].id, dull.id)  # archived, not deleted

    def test_consolidation_summarises_days_and_promotes_personal_facts(self):
        clock = Clock()
        store = MemoryStore(":memory:", clock=clock)
        for i in range(5):
            store.store(f"User: chore {i} → Aether: done", kind="episode", importance=0.3,
                        created=clock.now - 5 * DAY + i)
        store.store("User: my sister lives in Berlin → Aether: noted", kind="episode", importance=0.6,
                    created=clock.now - 5 * DAY + 10)
        seen = []
        summaries = store.consolidate(lambda texts: seen.extend(texts) or "five chores were done")
        self.assertEqual(len(summaries), 1)
        self.assertIn("five chores were done", summaries[0].text)
        self.assertEqual(len(summaries[0].summary_of), 5)
        self.assertNotIn("sister", " ".join(seen))  # promoted, not summarised
        fact = store.search("sister Berlin")[0]
        self.assertEqual((fact.kind, fact.text), ("fact", "my sister lives in Berlin"))
        self.assertEqual(sum(not r.archived for r in store._records.values()), 2)
        self.assertEqual(store.consolidate(None), [])  # nothing left to do

    def test_a_known_fact_is_reinforced_not_duplicated(self):
        store = MemoryStore(":memory:")
        first = store.store("I prefer tea.", kind="fact", importance=0.4)
        again = store.store("i prefer tea", kind="fact", importance=0.8)
        self.assertIs(first, again)
        self.assertEqual((len(store), first.importance, first.access_count), (1, 0.8, 1))

    def test_index_terms_make_a_memory_findable_by_other_words(self):
        store = MemoryStore(":memory:")
        record = store.store("Priya runs our standup at 9:30", kind="fact")
        self.assertEqual(store.search("who is my boss"), [])
        store.set_keys(record.id, "manager, boss, team lead, 主管, 老闆, meeting")
        self.assertEqual(store.search("who is my boss")[0].id, record.id)
        self.assertEqual(store.search("我的老闆")[0].id, record.id)
        self.assertEqual(store.unencoded(), [])

    def test_salience(self):
        self.assertGreater(salience("我妹妹住在台中"), salience("今天天氣如何"))
        self.assertGreater(salience("My landlord is Mr. Okafor"), salience("what's a good book?"))
        self.assertEqual(said_by_user("User: hi there → Aether: hello"), "hi there")


@unittest.skipUnless(HAS_VECTORS, "no on-device sentence vectors (swiftc or NaturalLanguage missing)")
class VectorTest(unittest.TestCase):
    def test_meaning_beats_missing_keywords(self):
        store = MemoryStore(":memory:", embedder=EMBEDDER)
        cat = store.store("我養的貓叫麻糬，是一隻橘貓", kind="fact")
        store.store("今天股市下跌了三個百分點", kind="episode")
        store.store("my sister lives in Berlin", kind="fact")
        store.store("the printer needs new ink", kind="episode")
        self.assertEqual(store.search("我的寵物叫什麼名字")[0].id, cat.id)
        self.assertEqual(store.search("where does my sibling live")[0].text, "my sister lives in Berlin")
        self.assertTrue(store.stats()["vectors"])

    def test_vectors_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "m.db", embedder=EMBEDDER)
            store.store("我養的貓叫麻糬", kind="fact")
            store.conn.close()
            again = MemoryStore(Path(tmp) / "m.db", embedder=EMBEDDER)
            self.assertEqual(again.stats()["with_vectors"], 1)


class EpisodesTest(unittest.TestCase):
    def test_conversations_become_episodes_and_the_timeline_shows_them(self):
        model = ScriptedModel(ModelReply("Nice to meet you, Ada."))
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", body=None, mind=False)
            with app:
                app.chat("Hi, my name is Ada", timeout=10)
                self.assertTrue(wait_until(lambda: len(app.memory.store) == 1, 5))
                episode = app.memory.store.recent(1)[0]
                timeline = app.ui.request("Memory.Timeline", {"hours_ago": 1}).wait(5)
                stats = app.ui.request("Memory.Stats", None).wait(5)
        self.assertEqual(episode.kind, "episode")
        self.assertIn("my name is Ada", episode.text)
        self.assertIn("Nice to meet you", episode.text)
        self.assertGreaterEqual(episode.importance, 0.5)
        self.assertEqual([e["kind"] for e in timeline.value], ["episode"])
        self.assertEqual(stats.value["episodic"], 1)

    def test_upkeep_survives_a_broken_llm(self):
        def broken(texts):
            raise RuntimeError("model down")

        clock = Clock()
        memory = Memory(MemoryStore(":memory:", clock=clock), summarize=broken)
        memory.store = memory.store
        for i in range(4):
            memory.store.store(f"chore {i}", kind="episode", created=clock.now - 4 * DAY + i)
        report = memory.upkeep()
        self.assertEqual(len(report["summaries"]), 1)  # fell back to extractive


if __name__ == "__main__":
    unittest.main()
