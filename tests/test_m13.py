"""M13 — Cognitive Learning: behaviour improves from experience, not from longer prompts."""

import tempfile
import unittest
from pathlib import Path

from helpers import wait_until
from test_aether_lm import ScriptedModel

from aether.app.application import Application
from aether.components.lm import ModelReply
from aether.components.memory import Memory
from aether.components.memory.longterm import DAY, MemoryStore
from aether.mind import Mind, Router
from aether.mind.learning import FeedbackDetector, SalienceModel, ValueModel, path_of
from aether.security import Budgets


class Echo:
    def chat(self, messages, tools=None):
        return ModelReply("a summary")


class FeedbackTest(unittest.TestCase):
    def test_praise_correction_and_the_next_request(self):
        detector = FeedbackDetector()
        for text in ("謝謝", "thanks!", "太好了", "perfect"):
            self.assertEqual(detector.classify(text)[0], "positive", text)
        for text in ("不對，我要摘要", "that's not what I asked", "錯了", "wrong"):
            self.assertEqual(detector.classify(text)[0], "negative", text)
        for text in ("現在幾點", "open plan.md", "list the files"):
            self.assertEqual(detector.classify(text)[0], "neutral", text)
        self.assertEqual(detector.classify("no " + "x" * 200)[0], "neutral")  # long: a new request


class ValueTest(unittest.TestCase):
    def test_learns_and_reports_prediction_error(self):
        value = ValueModel(None)
        first = value.learn("讀 notes.txt", "expert:read_file", -1.0)
        self.assertLess(first, -0.5)  # it expected nothing in particular: big surprise
        for _ in range(10):
            last = value.learn("讀 notes.txt", "expert:read_file", -1.0)
        self.assertGreater(last, first)  # less surprised as it learns
        self.assertLess(value.predict("讀 plan.md", "expert:read_file"), -0.3)  # generalises to other files
        self.assertGreater(value.predict("讀 plan.md", "focused:files"), value.predict("讀 plan.md",
                                                                                        "expert:read_file"))

    def test_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            value = ValueModel(Path(tmp) / "value.json")
            value.learn("hi", "focused:chat", 1.0)
            value.save()
            self.assertEqual(ValueModel(Path(tmp) / "value.json").experience, value.experience)

    def test_router_escalates_a_path_expected_to_disappoint(self):
        value = ValueModel(None)
        router = Router(None, value=value, value_experience=5)
        self.assertEqual(path_of(router.route("讀 notes.txt").as_dict()), "expert:read_file")
        for _ in range(6):
            value.learn("讀 notes.txt", "expert:read_file", -1.0)
        route = router.route("讀 notes.txt").as_dict()
        self.assertEqual((path_of(route), route["escalated"]), ("focused:files", "expert:read_file"))
        self.assertEqual(path_of(router.route("現在幾點").as_dict()), "expert:time")  # others untouched
        self.assertEqual(router.stats.escalated, 1)


class MindLearningTest(unittest.TestCase):
    def test_corrections_steer_the_router_and_surprise_is_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "notes.txt").write_text("milk " * 50)
            app = Application(Echo(), workspace=ws, data_dir=Path(tmp) / "data", body=None, vectors=False,
                              budgets=Budgets(()))
            app.memory.idle_seconds = 1e9
            surprises = []
            app.core.registry_subscribe = None
            with app:
                app.mind.router.value_experience = 4
                original = app.mind.push

                def spy(name, value):
                    if name == "Mind.Surprise":
                        surprises.append(value)
                    return original(name, value)
                app.mind.push = spy
                paths = []
                for _ in range(8):
                    reply = app.chat("讀 notes.txt", timeout=10)
                    paths.append(path_of(app.lm.last_route))
                    app.chat("不對，我要摘要" if "milk" in reply else "謝謝", timeout=10)
                stats = app.ui.request("Mind.Stats", None).wait(5).value
        self.assertEqual(paths[0], "expert:read_file")
        self.assertNotEqual(paths[-1], "expert:read_file")
        self.assertGreaterEqual(stats["escalated"], 1)
        self.assertTrue(surprises)
        self.assertTrue(stats["learning"]["outcomes"])


class SalienceTest(unittest.TestCase):
    def test_rule_until_experienced_then_learned(self):
        model = SalienceModel(None, min_experience=10)
        self.assertEqual(model.blend("Bluebird is late", 0.3), 0.3)
        for _ in range(40):
            model.learn("User: Bluebird sprint update → Aether: ok", 1.0)
            model.learn("User: it rained today → Aether: ok", 0.0)
        self.assertGreater(model.blend("Bluebird demo moved", 0.3), model.blend("it rained again", 0.3))

    def test_memory_learns_from_recall_and_fading(self):
        clock = {"now": 1_800_000_000.0}
        model = SalienceModel(None, min_experience=1)
        memory = Memory(MemoryStore(":memory:", clock=lambda: clock["now"]), salience_model=model)
        project = memory.store.store("Bluebird release is on Friday", kind="episode", importance=0.3)
        memory.store.store("it rained", kind="episode", importance=0.2)
        memory._requester = "AetherLM"
        for _ in range(5):
            memory.on_request("Memory.Search", {"query": "Bluebird release"})
        clock["now"] += 200 * DAY
        memory.upkeep()
        self.assertEqual(model.experience, 6)  # five recalls, one fade
        self.assertFalse(project.archived)
        self.assertGreater(model.predict("Bluebird release"), model.predict("it rained"))


if __name__ == "__main__":
    unittest.main()
