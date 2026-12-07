"""M11 — Modular Cognition: the LLM is no longer the whole brain."""

import tempfile
import unittest
from pathlib import Path

from test_aether_lm import ScriptedModel
from test_m2 import call

from aether.app.application import Application, default_policy
from aether.components.lm import ModelReply
from aether.mind import EXPERTS, Router, group_of, nn
from aether.security import Operation


def names(tools):
    return {t["function"]["name"] for t in tools or []}


class ModulesTest(unittest.TestCase):
    def test_softmax_learns_and_round_trips(self):
        module = nn.Softmax(["a", "b"])
        data = [(nn.features(t), "a") for t in ("red apple", "green apple", "apple pie")] + \
               [(nn.features(t), "b") for t in ("blue car", "fast car", "car engine")]
        module.fit(data, epochs=30)
        self.assertGreater(module.predict(nn.features("apple juice"))["a"], 0.6)
        with tempfile.TemporaryDirectory() as tmp:
            nn.save(module, Path(tmp) / "m.json", note=1)
            again, extra = nn.load(Path(tmp) / "m.json")
        self.assertEqual(extra["note"], 1)
        self.assertAlmostEqual(again.predict(nn.features("car"))["b"], module.predict(nn.features("car"))["b"], 4)

    def test_mlp_fits_a_non_linear_target(self):
        net = nn.MLP(outputs=1, hidden=8, lr=0.1, seed=1)
        xor = [({1: 1.0}, 0.0), ({2: 1.0}, 0.0), ({1: 1.0, 2: 1.0}, 1.0), ({3: 1.0}, 1.0)]
        for _ in range(800):
            for x, y in xor:
                net.update(x, [y])
        for x, y in xor:
            self.assertAlmostEqual(net.predict(x)[0], y, delta=0.2)
        again = nn.MLP.from_dict(net.to_dict())
        self.assertAlmostEqual(again.predict({1: 1.0, 2: 1.0})[0], net.predict({1: 1.0, 2: 1.0})[0], 4)

    def test_features_handle_chinese_and_flags(self):
        x = nn.features("打開 notes.txt 嗎?")
        self.assertTrue(x)
        self.assertAlmostEqual(sum(v * v for v in x.values()), 1.0, 5)


class RouterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.router = Router(None)

    def test_intents_and_paths(self):
        cases = {
            "現在幾點": ("time", "time"),
            "list the files": ("files", "list_files"),
            "讀 notes.txt": ("files", "read_file"),
            "remember that I like jazz": ("remember", "remember"),
        }
        for text, (intent, expert) in cases.items():
            route = self.router.route(text)
            self.assertEqual((route.intent, route.expert and route.expert["expert"]), (intent, expert), text)
        chat = self.router.route("tell me something interesting about whales")
        self.assertEqual((chat.intent, chat.tools, chat.expert), ("chat", (), None))

    def test_experts_refuse_what_they_cannot_parse(self):
        self.assertIsNone(EXPERTS["read_file"].plan("open notes.txt and fix the typos"))
        self.assertIsNone(EXPERTS["read_file"].plan("compare a.txt with b.txt"))
        self.assertIsNone(EXPERTS["remember"].plan("remember?"))
        self.assertIsNone(EXPERTS["list_files"].plan("delete the files"))

    def test_low_confidence_gets_everything(self):
        route = self.router.route("zxqv blorp")
        self.assertIsNone(route.tools)

    def test_learns_from_the_llm(self):
        router = Router(None)
        text = "frobnicate the quarterly widgets"
        self.assertNotEqual(router.route(text).intent, "web")
        for _ in range(12):
            route = router.route(text).as_dict()
            route["tools"] = None  # the LLM ran with everything ...
            router.observe(text, route, ["Network.Fetch"])  # ... and chose the web
        self.assertEqual(router.route(text).intent, "web")
        self.assertEqual(router.stats.learned, 12)
        # a focused run teaches nothing: the router limited the choice itself
        focused = {**router.route(text).as_dict(), "tools": ["Network."], "expert": None}
        self.assertIsNone(router.observe(text, focused, ["FileSystem.ReadFile"]))

    def test_persists_and_retrains_when_the_seed_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "intent.json"
            first = Router(path)
            first.model.updates = 4242
            first._save()
            self.assertEqual(Router(path).model.updates, 4242)
            import json
            data = json.loads(path.read_text())
            data["seed"] = "old"
            path.write_text(json.dumps(data))
            self.assertNotEqual(Router(path).model.updates, 4242)

    def test_group_of_prefers_the_most_specific_prefix(self):
        self.assertEqual(group_of("Memory.Search"), "recall")
        self.assertEqual(group_of("Memory.Store"), "web")  # "Memory.Store" beats "Memory."
        self.assertEqual(group_of("Body.Type"), "screen")


class AppTest(unittest.TestCase):
    def app(self, model, tmp, **kwargs):
        ws = Path(tmp) / "ws"
        ws.mkdir()
        (ws / "notes.txt").write_text("milk\n")
        return Application(model, workspace=ws, data_dir=":memory:", body=None, **kwargs)

    def test_experts_answer_without_the_llm_and_through_security(self):
        model = ScriptedModel()  # any LLM call would fail: nothing is scripted
        with tempfile.TemporaryDirectory() as tmp, self.app(model, tmp) as app:
            self.assertIn("milk", app.chat("讀 notes.txt", timeout=10))
            self.assertEqual(app.lm.last_actions, ["FileSystem.ReadFile:COMPLETED"])
            self.assertIn("記住了", app.chat("記住我的貓叫麻糬", timeout=10))
            self.assertIn("麻糬", app.memory.store.recent(1)[0].text)
            self.assertIn("notes.txt", app.chat("list the files", timeout=10))
            self.assertIn("20", app.chat("what time is it", timeout=10))
            audit = [e.get("capability") for e in app.security.audit.entries()
                     if e.get("component") == "AetherLM" and e["kind"] == "exec"]
        self.assertEqual(model.calls, [])
        self.assertIn("FileSystem.ReadFile", audit)  # the expert's call was judged as AetherLM's
        self.assertIn("Memory.Store", audit)

    def test_a_denied_expert_call_falls_back_to_the_llm(self):
        model = ScriptedModel(ModelReply("I can't read files right now."))
        with tempfile.TemporaryDirectory() as tmp:
            app = self.app(model, tmp)
            app.lm.request = _deny(app.lm.request, "FileSystem.ReadFile")
            with app:
                reply = app.chat("讀 notes.txt", timeout=10)
        self.assertEqual(reply, "I can't read files right now.")
        self.assertEqual(len(model.calls), 1)
        self.assertGreater(len(names(model.calls[0]["tools"])), 3)  # fell back to everything

    def test_focused_tools_and_widening(self):
        model = ScriptedModel(call("Mind__MoreTools"), call("FileSystem__ListDir"), ModelReply("done"))
        with tempfile.TemporaryDirectory() as tmp, self.app(model, tmp) as app:
            app.chat("tell me a story about whales", timeout=10)
            stats = app.mind.router.stats.as_dict()
        first, second = names(model.calls[0]["tools"]), names(model.calls[1]["tools"])
        self.assertEqual(first, {"Mind__MoreTools"})  # chat: no tools but the way to more
        self.assertIn("FileSystem__ListDir", second)
        self.assertNotIn("Mind__Route", second | first)
        self.assertEqual(stats["widened"], 1)
        self.assertEqual(stats["learned"], 1)  # widened, so the LLM's choice was a lesson

    def test_a_hidden_tool_call_widens_instead_of_failing(self):
        model = ScriptedModel(call("FileSystem__ListDir"), ModelReply("ok"))
        with tempfile.TemporaryDirectory() as tmp, self.app(model, tmp) as app:
            app.chat("tell me a story about whales", timeout=10)
            actions = app.lm.last_actions
        self.assertEqual(actions, ["FileSystem.ListDir:COMPLETED"])

    def test_policy_keeps_the_router_internal(self):
        policy = default_policy()
        self.assertTrue(policy.is_allowed("AetherLM", Operation.EXEC, "Mind.Route"))
        self.assertFalse(policy.is_allowed("Cognition", Operation.EXEC, "Mind.Observe"))
        self.assertFalse(policy.is_allowed("AetherLM", Operation.EXEC, "Mind.Stats"))


def _deny(request, capability):
    from aether.core import Result, Ticket

    def wrapped(name, params=None, *args, **kwargs):
        if name == capability:
            return Ticket(Result.rejected("PERMISSION_DENIED", "denied for the test"))
        return request(name, params, *args, **kwargs)
    return wrapped


if __name__ == "__main__":
    unittest.main()
