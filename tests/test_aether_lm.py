import json
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application, default_policy
from aether.components.filesystem import LIST_DIR, READ_FILE, FileSystem
from aether.components.lm import ModelError, ModelReply, ToolCall
from aether.components.lm.llama_cpp import parse_message
from aether.components.memory import ConversationMemory, ConversationStorage
from aether.core import AetherCore, ComponentError, Status
from aether.security import Policy, SecurityCore


class ScriptedModel:
    """Fake ModelBackend: returns queued replies and records what it saw."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, messages, tools=None):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def memory():
    return ConversationMemory(ConversationStorage(":memory:"))


class AetherLMTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        (self.workspace / "notes.txt").write_text("Aether M1 works", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_plain_conversation_is_remembered(self):
        model = ScriptedModel(ModelReply("Hello!"), ModelReply("You said hi."))
        mem = memory()
        with Application(model, mem, self.workspace, data_dir=":memory:") as app:
            self.assertEqual(app.chat("hi", timeout=2), "Hello!")
            self.assertEqual(app.chat("what did I say?", timeout=2), "You said hi.")

        roles = [m["role"] for m in model.calls[1]["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertEqual([m["role"] for m in mem.messages][-2:], ["user", "assistant"])

    def test_tool_call_goes_through_core_and_security(self):
        model = ScriptedModel(
            ModelReply("", (ToolCall("c1", "FileSystem__ReadFile", {"path": "notes.txt"}, '{"path": "notes.txt"}'),)),
            ModelReply("The note says Aether M1 works."),
        )
        with Application(model, memory(), self.workspace, data_dir=":memory:") as app:
            self.assertEqual(app.chat("read my note", timeout=2), "The note says Aether M1 works.")

        tool_names = {t["function"]["name"] for t in model.calls[0]["tools"]}
        self.assertEqual(tool_names, {
            "FileSystem__ReadFile", "FileSystem__ListDir", "FileSystem__WriteFile", "FileSystem__DeleteFile",
            "FileSystem__Rollback", "FileSystem__Journal", "Memory__Store", "Memory__Search", "Memory__Timeline",
            "Perception__Look", "Perception__Listen", "Perception__Stats",
        })

        tool_message = model.calls[1]["messages"][-1]
        self.assertEqual(tool_message["role"], "tool")
        self.assertEqual(json.loads(tool_message["content"]), {"status": "COMPLETED", "value": "Aether M1 works"})

    def test_llm_request_is_not_execution_authority(self):
        model = ScriptedModel(ModelReply("I cannot read files."))
        policy = default_policy()
        policy.revoke("AetherLM", "EXEC")
        with Application(model, memory(), self.workspace, policy, data_dir=":memory:") as app:
            app.chat("read my note", timeout=2)
            denied = app.lm.request(READ_FILE, {"path": "notes.txt"})
        self.assertIsNone(model.calls[0]["tools"])
        self.assertEqual(denied.result.code, "NO_PERMISSION")

    def test_bad_tool_calls_are_reported_to_the_model(self):
        model = ScriptedModel(
            ModelReply("", (
                ToolCall("c1", "Nope__Tool", {}, "{}"),
                ToolCall("c2", "FileSystem__ReadFile", None, "{bad json"),
                ToolCall("c3", "FileSystem__ReadFile", {"path": "../etc/passwd"}, ""),
            )),
            ModelReply("done"),
        )
        with Application(model, memory(), self.workspace, data_dir=":memory:") as app:
            app.chat("go", timeout=2)

        results = [json.loads(m["content"]) for m in model.calls[1]["messages"] if m["role"] == "tool"]
        self.assertEqual([r.get("code") for r in results], ["INVALID_CAPABILITY", "INVALID_TYPE", "UNSAFE"])

    def test_tool_rounds_are_bounded(self):
        call = ToolCall("c", "FileSystem__ListDir", {}, "{}")
        model = ScriptedModel(*[ModelReply("", (call,))] * 2, ModelReply("gave up"))
        with Application(model, memory(), self.workspace, data_dir=":memory:") as app:
            app.lm.max_tool_rounds = 2
            self.assertEqual(app.chat("loop", timeout=2), "gave up")
        self.assertIsNone(model.calls[-1]["tools"])

    def test_model_failure_is_reported(self):
        model = ScriptedModel(ModelError("cannot reach llama-server"))
        with Application(model, memory(), self.workspace, data_dir=":memory:") as app:
            with self.assertLogs("aether.AetherLM", "WARNING"):
                reply = app.chat("hi", timeout=2)
            self.assertIn("cannot reach llama-server", reply)
            self.assertEqual(app.lm.read("AetherLM.Current.Status"), "error")
            self.assertEqual(app.core.health()["AetherLM"].error_count, 1)

    def test_messages_wait_for_the_model_to_come_back(self):
        """M18: a message that arrives while the model is offline is answered when it returns."""
        model = ScriptedModel(ModelError("offline"), ModelError("still offline"), ModelReply("Here you go."))
        app = Application(model, memory(), self.workspace, data_dir=":memory:")
        app.lm.tick_interval = 0.05
        with app:
            with self.assertLogs("aether.AetherLM", "WARNING"):
                notice = app.chat("what's in notes.txt?", timeout=2)
            self.assertIn("answer this when it's back", notice)
            late = app.ui.wait_reply(5)
            self.assertIn("Here you go.", late)
            self.assertIn("You asked", late)
            self.assertEqual(app.lm.deferred, [])
            users = [m for m in app.lm.memory.messages if m["role"] == "user"]
            self.assertEqual(len(users), 1)  # one exchange, not a duplicate question


    def test_a_visitors_message_is_not_kept_for_later(self):
        """12-10: the visit is over when the model comes back; the late answer went to the user's inbox."""
        model = ScriptedModel(ModelError("offline"), ModelReply("late"))
        app = Application(model, memory(), self.workspace, data_dir=":memory:")
        app.lm.tick_interval = 0.05
        with app:
            with self.assertLogs("aether.AetherLM", "WARNING"):
                app.ui.say("你好", visitor="Claude")
                self.assertIn("無法思考", app.ui.wait_reply(2))
            self.assertEqual(app.lm.deferred, [])
            self.assertIsNone(app.ui.wait_reply(0.3))


    def test_the_notice_says_why(self):
        from aether.components.lm.component import offline_notice
        long = ModelError("{'code': 400, 'message': 'request (10487 tokens) exceeds the available context size "
                          "(8192 tokens)', 'type': 'exceed_context_size_error'}")
        self.assertIn("太長", offline_notice(long, True))
        self.assertNotIn("離線", offline_notice(long, True))
        self.assertIn("擠滿", offline_notice(ModelError("{'code': 500, 'message': 'Context size has been exceeded.'}"), True))
        self.assertIn("離線", offline_notice(ModelError("cannot reach llama-server"), True))
        self.assertIn("先不回", offline_notice(ModelError("cannot reach llama-server"), True, kept=False))


class FileSystemTest(unittest.TestCase):

    def test_confined_to_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("x" * 50, encoding="utf-8")
            (root / "sub").mkdir()
            (root / "bin.dat").write_bytes(b"\xff\xfe\x00")

            core = AetherCore(SecurityCore(Policy().allow("*", "EXEC", "FileSystem.*")))
            fs = FileSystem(root, max_chars=10)
            core.register(fs)
            with core:
                read = fs.request(READ_FILE, {"path": "a.txt"}).wait(1)
                self.assertEqual((read.value, read.message), ("x" * 10, "truncated to 10 characters"))
                self.assertEqual(fs.request(LIST_DIR).wait(1).value, ["a.txt", "bin.dat", "sub/"])
                self.assertEqual(fs.request(READ_FILE, {"path": "../x"}).wait(1).code, ComponentError.UNSAFE)
                self.assertEqual(fs.request(READ_FILE, {"path": "sub"}).wait(1).code, ComponentError.NOT_FOUND)
                self.assertEqual(fs.request(READ_FILE, {"path": "bin.dat"}).wait(1).code, "UNSUPPORTED")
                self.assertEqual(fs.request(LIST_DIR, {"path": "/"}).wait(1).status, Status.REJECTED)


class ParseMessageTest(unittest.TestCase):

    def test_openai_tool_calls(self):
        reply = parse_message({
            "content": None,
            "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "X__Y", "arguments": '{"k": 1}'}},
                {"type": "function", "function": {"name": "X__Z", "arguments": "not json"}},
                {"id": "c", "function": {"name": "X__W", "arguments": {"k": 2}}},
            ],
        })
        self.assertEqual(reply.content, "")
        self.assertEqual([(c.id, c.name, c.arguments) for c in reply.tool_calls], [
            ("a", "X__Y", {"k": 1}),
            ("call_1", "X__Z", None),
            ("c", "X__W", {"k": 2}),
        ])

    def test_memory_window(self):
        mem = ConversationMemory(ConversationStorage(":memory:"), max_messages=2)
        for i in range(5):
            mem.add_user(str(i))
        self.assertEqual([m["content"] for m in mem.get_messages()][1:], ["3", "4"])
        self.assertEqual(mem.get_messages()[0]["role"], "system")


if __name__ == "__main__":
    unittest.main()
