"""M2 — Internal Cognition: memory retrieval, tasks, attention, internal sources."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from helpers import wait_until

from aether.app.application import Application
from aether.components.autonomy import Attention, Reflection, Rule, WorkspaceWatcher
from aether.components.lm import ModelReply, ToolCall
from aether.components.lm.cognition import TASK_PROMPT
from aether.components.memory import Memory, MemoryStore
from aether.components.tasks import TaskStatus, TaskStore, Tasks
from aether.core import AbstractComponent, AetherCore, Result, Schema
from aether.security import Operation, Policy, SecurityCore


class Probe(AbstractComponent):
    """Makes requests under a chosen identity and records what it receives."""

    name = "Probe"

    def __init__(self, name=None, subscribe=()):
        super().__init__(name)
        self.patterns = subscribe
        self.received = []

    def define(self, dmz):
        if self.patterns:
            dmz.subscribe(*self.patterns)

    def on_data(self, handle):
        self.received.append((handle.name, dict(handle.value) if hasattr(handle.value, "keys") else handle.value))

    def names(self):
        return [name for name, _ in self.received]


class FakeExecutor(AbstractComponent):
    name = "Cognition"

    def __init__(self, outcomes=None, gate=None):
        super().__init__()
        self.outcomes = outcomes or {}
        self.gate = gate
        self.seen = []

    def define(self, dmz):
        dmz.capability("Cognition.RunTask", Schema.struct(
            task_id=int, goal=str, context=Schema(str, optional=True), deadline=Schema(float, optional=True),
        ))

    def on_request(self, name, params):
        self.seen.append(params["goal"])
        if self.gate is not None:
            self.gate.wait(3)
        outcome = self.outcomes.get(params["goal"])
        if outcome is not None:
            return outcome
        return Result.completed(value={"ok": True, "summary": f"did {params['goal']}"})


class Status(AbstractComponent):
    """Stands in for AetherLM.Current.Status."""

    name = "AetherLM"

    def define(self, dmz):
        dmz.current("AetherLM.Current.Status", Schema(str))


def open_policy():
    return (
        Policy()
        .allow("*", Operation.EXEC, "*")
        .allow("*", Operation.READ, "*")
    )


# ----------------------------------------------------------------------
# Memory
# ----------------------------------------------------------------------

class MemoryStoreTest(unittest.TestCase):

    def test_search_chinese_and_english(self):
        store = MemoryStore(":memory:")
        meeting = store.store("檔案 meeting.txt：週五下午三點開會，討論 M2 進度。", "summary")
        language = store.store("使用者喜歡用繁體中文溝通。", "preference")
        speed = store.store("Qwen3.5-9B runs at 27 tok/s on the M2 Pro.", "fact")

        self.assertEqual(store.search("什麼時候開會")[0].id, meeting.id)
        self.assertEqual(store.search("中文")[0].id, language.id)
        self.assertEqual(store.search("how fast is qwen")[0].id, speed.id)
        self.assertEqual(store.search("天氣如何"), [])
        self.assertEqual(store.search("   "), [])

    def test_importance_breaks_ties_and_access_is_counted(self):
        store = MemoryStore(":memory:")
        low = store.store("咖啡機在三樓", importance=0.1)
        high = store.store("咖啡機在二樓", importance=0.9)

        hits = store.search("咖啡機")
        self.assertEqual([h.id for h in hits], [high.id, low.id])
        self.assertEqual(hits[0].access_count, 1)

    def test_records_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.db"
            store = MemoryStore(path)
            store.store("Aether 的工作目錄是 data/workspace")
            store.close()

            reopened = MemoryStore(path)
            self.assertEqual(len(reopened), 1)
            self.assertEqual(len(reopened.search("工作目錄")), 1)


class MemoryComponentTest(unittest.TestCase):

    def test_store_records_the_requester_and_emits_an_event(self):
        memory = Memory(MemoryStore(":memory:"))
        writer = Probe("Writer")
        listener = Probe("Listener", subscribe=("Memory.Stored",))
        core = AetherCore(SecurityCore(open_policy()))
        for component in (memory, writer, listener):
            core.register(component)

        with core:
            result = writer.request("Memory.Store", {"text": "記得買牛奶", "kind": "note"}).wait(2)
            self.assertTrue(result.ok, result)
            hits = writer.request("Memory.Search", {"query": "牛奶"}).wait(2).value
            empty = writer.request("Memory.Store", {"text": "  "}).wait(2)
            self.assertTrue(wait_until(lambda: listener.received))

        self.assertEqual(hits[0]["source"], "Writer")
        self.assertFalse(empty.ok)
        self.assertEqual(listener.received[0][1]["source"], "Writer")


# ----------------------------------------------------------------------
# Tasks
# ----------------------------------------------------------------------

class TasksTest(unittest.TestCase):

    def build(self, executor=None, **options):
        self.store = TaskStore(":memory:")
        self.tasks = Tasks(self.store, quiet_seconds=0.0, retry_seconds=0.05, **options)
        self.tasks.tick_interval = 0.02
        self.executor = executor if executor is not None else FakeExecutor()
        self.internal = Probe("Attention")
        self.user = Probe("User")
        self.listener = Probe("Listener", subscribe=("Tasks.*",))
        self.core = AetherCore(SecurityCore(open_policy()))
        for component in (self.tasks, self.executor, self.internal, self.user, self.listener):
            self.core.register(component)
        return self.core

    def propose(self, probe, goal, **extra):
        return probe.request("Tasks.Propose", {"goal": goal, **extra}).wait(2)

    def status(self, task_id):
        return self.store.get(task_id).status

    def test_lifecycle_from_proposal_to_completion(self):
        with self.build():
            result = self.propose(self.internal, "整理筆記")
            self.assertTrue(result.ok)
            task_id = result.value["id"]
            self.assertTrue(wait_until(lambda: self.status(task_id) == TaskStatus.COMPLETED))
            self.assertTrue(wait_until(lambda: "Tasks.Completed" in self.listener.names()))

        record = self.store.get(task_id)
        self.assertEqual(record.requester, "Attention")
        self.assertEqual(record.result, "did 整理筆記")
        events = [n for n in self.listener.names() if n != "Tasks.Current.Queue"]
        self.assertEqual(events, ["Tasks.Created", "Tasks.Started", "Tasks.Completed"])

    def test_priority_order_and_duplicates(self):
        gate = threading.Event()
        with self.build(FakeExecutor(gate=gate)):
            first = self.propose(self.internal, "先佔住執行器")
            self.assertTrue(wait_until(lambda: self.executor.seen))
            self.propose(self.internal, "低優先", priority=1)
            self.propose(self.internal, "高優先", priority=9)
            duplicate = self.propose(self.internal, "低優先")
            gate.set()
            self.assertTrue(wait_until(lambda: len(self.executor.seen) == 3))

        self.assertTrue(first.ok)
        self.assertTrue(duplicate.value["duplicate"])
        self.assertEqual(self.executor.seen, ["先佔住執行器", "高優先", "低優先"])

    def test_failures_and_subtask_depth(self):
        outcomes = {
            "會失敗": Result.completed(value={"ok": False, "summary": "找不到檔案"}),
            "會出錯": Result.failed("UNAVAILABLE", "model down"),
        }
        with self.build(FakeExecutor(outcomes), max_depth=1):
            failing = self.propose(self.internal, "會失敗").value["id"]
            erroring = self.propose(self.internal, "會出錯").value["id"]
            parent = self.propose(self.internal, "父任務").value["id"]
            child = self.propose(self.internal, "子任務", parent=parent).value["id"]
            too_deep = self.propose(self.internal, "孫任務", parent=child)
            missing_parent = self.propose(self.internal, "孤兒", parent=999)
            self.assertTrue(wait_until(lambda: self.status(child) == TaskStatus.COMPLETED))

        self.assertEqual(self.status(failing), TaskStatus.FAILED)
        self.assertEqual(self.store.get(failing).result, "找不到檔案")
        self.assertEqual(self.status(erroring), TaskStatus.FAILED)
        self.assertEqual(self.store.get(child).depth, 1)
        self.assertEqual(too_deep.code, "TOO_DEEP")
        self.assertEqual(missing_parent.code, "NOT_FOUND")

    def test_cancel_a_queued_task(self):
        gate = threading.Event()
        with self.build(FakeExecutor(gate=gate)):
            self.propose(self.internal, "佔住")
            self.assertTrue(wait_until(lambda: self.executor.seen))
            queued = self.propose(self.internal, "被取消").value["id"]
            cancel = self.user.request("Tasks.Cancel", {"id": queued}).wait(2)
            again = self.user.request("Tasks.Cancel", {"id": queued}).wait(2)
            gate.set()
            time.sleep(0.2)

        self.assertTrue(cancel.ok)
        self.assertFalse(again.ok)
        self.assertEqual(self.status(queued), TaskStatus.CANCELLED)
        self.assertNotIn("被取消", self.executor.seen)

    def test_hourly_cap_delays_internal_tasks_but_not_user_tasks(self):
        with self.build(max_internal_per_hour=1):
            self.propose(self.internal, "內部一")
            self.assertTrue(wait_until(lambda: self.executor.seen == ["內部一"]))
            delayed = self.propose(self.internal, "內部二").value["id"]
            self.propose(self.user, "使用者要求")
            self.assertTrue(wait_until(lambda: "使用者要求" in self.executor.seen))
            time.sleep(0.2)

        self.assertEqual(self.status(delayed), TaskStatus.QUEUED)
        self.assertNotIn("內部二", self.executor.seen)

    def test_waits_while_the_conversation_is_busy(self):
        status = Status()
        self.build()
        self.core.register(status)
        with self.core:
            status.push("AetherLM.Current.Status", "thinking")
            task_id = self.propose(self.internal, "等聊天結束").value["id"]
            time.sleep(0.2)
            self.assertEqual(self.status(task_id), TaskStatus.QUEUED)
            status.push("AetherLM.Current.Status", "idle")
            self.assertTrue(wait_until(lambda: self.status(task_id) == TaskStatus.COMPLETED))

    def test_tasks_running_at_shutdown_are_marked_interrupted(self):
        store = TaskStore(":memory:")
        stale = store.create("上次沒做完", "test", "Attention", 5)
        store.update(stale.id, status=TaskStatus.RUNNING)

        tasks = Tasks(store)
        core = AetherCore(SecurityCore(open_policy()))
        core.register(tasks)
        with core:
            pass

        self.assertEqual(store.get(stale.id).status, TaskStatus.FAILED)
        self.assertIn("interrupted", store.get(stale.id).result)


# ----------------------------------------------------------------------
# Internal sources and attention
# ----------------------------------------------------------------------

class WorkspaceWatcherTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        self.index = Path(self.tmp.name) / "index.json"

    def tearDown(self):
        self.tmp.cleanup()

    def run_watcher(self, action):
        watcher = WorkspaceWatcher(self.root, self.index)
        watcher.tick_interval = 0.02
        listener = Probe("Listener", subscribe=("Workspace.*",))
        core = AetherCore(SecurityCore(open_policy()))
        core.register(watcher)
        core.register(listener)
        with core:
            action(listener)
        return listener

    def test_existing_files_are_baseline_then_changes_are_reported(self):
        (self.root / "old.txt").write_text("old", encoding="utf-8")

        def action(listener):
            time.sleep(0.1)
            self.assertEqual(listener.received, [])
            (self.root / "sub").mkdir()
            (self.root / "sub" / "new.txt").write_text("new", encoding="utf-8")
            (self.root / ".hidden").write_text("x", encoding="utf-8")
            self.assertTrue(wait_until(lambda: listener.received))
            (self.root / "old.txt").write_text("old but longer", encoding="utf-8")
            self.assertTrue(wait_until(lambda: len(listener.received) == 2))
            (self.root / "old.txt").unlink()
            self.assertTrue(wait_until(lambda: len(listener.received) == 3))

        listener = self.run_watcher(action)
        self.assertEqual(listener.received, [
            ("Workspace.FileAdded", {"path": "sub/new.txt", "size": 3}),
            ("Workspace.FileChanged", {"path": "old.txt", "size": 14}),
            ("Workspace.FileRemoved", {"path": "old.txt"}),
        ])

    def test_files_added_while_stopped_are_noticed_on_start(self):
        self.run_watcher(lambda listener: time.sleep(0.05))
        (self.root / "while-off.txt").write_text("hello", encoding="utf-8")

        listener = self.run_watcher(lambda listener: wait_until(lambda: listener.received))
        self.assertEqual(listener.received, [("Workspace.FileAdded", {"path": "while-off.txt", "size": 5})])


class ReflectionTest(unittest.TestCase):

    def test_due_only_after_enough_turns_and_a_quiet_period(self):
        reflection = Reflection(min_turns=2, idle_seconds=0.2)
        reflection.tick_interval = 0.02
        listener = Probe("Listener", subscribe=("Reflection.Due",))
        core = AetherCore(SecurityCore(open_policy()))
        for component in (reflection, listener):
            core.register(component)

        # Minimal stand-ins for the chat event types.
        class UserSide(AbstractComponent):
            name = "User"

            def define(self, dmz):
                dmz.event("User.Input", Schema.struct(text=str))

        class LMSide(AbstractComponent):
            name = "AetherLM"

            def define(self, dmz):
                dmz.event("AetherLM.Response", Schema.struct(text=str))

        user, lm = UserSide(), LMSide()
        core.register(user)
        core.register(lm)

        with core:
            user.push("User.Input", {"text": "我比較喜歡用 Python"})
            lm.push("AetherLM.Response", {"text": "好的，記住了"})
            time.sleep(0.3)
            self.assertEqual(listener.received, [])  # only one user turn
            user.push("User.Input", {"text": "專案放在 Documents"})
            time.sleep(0.05)
            self.assertEqual(listener.received, [])  # not quiet yet
            self.assertTrue(wait_until(lambda: listener.received))

        payload = listener.received[0][1]
        self.assertEqual(payload["turns"], 2)
        self.assertIn("使用者：我比較喜歡用 Python", payload["transcript"])
        self.assertIn("Aether：好的，記住了", payload["transcript"])

    def test_a_visitor_is_not_written_down_as_the_user(self):
        # 12-12 10:37: Claude's words during a visit were consolidated as "使用者 Claude …"
        from types import SimpleNamespace
        reflection = Reflection()
        reflection.on_data(SimpleNamespace(name="User.Input", value={"text": "我喜歡對話寫得好的書", "visitor": "Claude"}))
        reflection.on_data(SimpleNamespace(name="AetherLM.Response", value={"text": "我也是"}))
        reflection.on_data(SimpleNamespace(name="User.Input", value={"text": "專案放在 Documents"}))
        lines = reflection._lines
        self.assertEqual(lines[0], "Claude（訪客，不是使用者）：我喜歡對話寫得好的書")
        self.assertEqual(lines[2], "使用者：專案放在 Documents")
        self.assertFalse(lines[0].startswith("使用者"))
        self.assertEqual(reflection._user_turns, 2)  # a visit is still a conversation worth reflecting on

    def test_a_visit_alone_says_there_is_no_user_to_learn_about(self):
        # 12-13 10:07: only Claude spoke, yet a "使用者傾向於…" preference was filed (it was Aether's own habit)
        from types import SimpleNamespace
        for lines, expect_note in (([("Claude", "你剛才是順著補的嗎？")] * 2, True),
                                   ([("Claude", "嗨"), (None, "我回來了")], False)):
            reflection, sent = Reflection(min_turns=2, idle_seconds=0.0), []
            reflection.push = lambda name, value: sent.append(value)
            for visitor, text in lines:
                value = {"text": text, **({"visitor": visitor} if visitor else {})}
                reflection.on_data(SimpleNamespace(name="User.Input", value=value))
            reflection.tick()
            self.assertEqual(len(sent), 1)
            self.assertEqual("沒有使用者的偏好可記" in sent[0]["transcript"], expect_note)
            self.assertEqual(reflection._visitor_turns, 0)  # counted afresh for the next conversation


class AttentionTest(unittest.TestCase):

    def test_rules_turn_events_into_proposals(self):
        attention = Attention(rules=(Rule("Source.*", "處理 {path}", priority=7, context="大小 {size}"),))
        store = TaskStore(":memory:")
        tasks = Tasks(store)
        tasks.tick_interval = 60  # never dispatch in this test

        class Source(AbstractComponent):
            name = "Source"

            def define(self, dmz):
                dmz.event("Source.Thing", Schema.struct(path=str, size=int))
                dmz.event("Source.Other", Schema.struct(name=str))

        source = Source()
        core = AetherCore(SecurityCore(open_policy()))
        for component in (attention, tasks, source):
            core.register(component)

        with core:
            source.push("Source.Thing", {"path": "a.txt", "size": 3})
            source.push("Source.Other", {"name": "missing field"})  # template cannot be filled
            self.assertTrue(wait_until(lambda: store.list()))
            time.sleep(0.1)

        records = store.list()
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].goal, records[0].priority, records[0].context, records[0].source),
                         ("處理 a.txt", 7, "大小 3", "Source.Thing"))
        self.assertEqual(records[0].requester, "Attention")


# ----------------------------------------------------------------------
# End to end: Aether creates, runs and finishes a task by itself
# ----------------------------------------------------------------------

class RoleModel:
    """Scripted model shared by AetherLM and Cognition; picks a script by system prompt."""

    def __init__(self, task_replies, chat_replies):
        self.task_replies = list(task_replies)
        self.chat_replies = list(chat_replies)
        self.task_calls = []
        self.chat_calls = []
        self.lock = threading.Lock()

    def chat(self, messages, tools=None):
        with self.lock:
            record = {"messages": [dict(m) for m in messages], "tools": tools}
            if messages[0]["content"] == TASK_PROMPT:
                self.task_calls.append(record)
                return self.task_replies.pop(0)
            self.chat_calls.append(record)
            return self.chat_replies.pop(0)


def call(_tool, **arguments):
    raw = json.dumps(arguments, ensure_ascii=False)
    return ModelReply("", (ToolCall(f"c-{_tool}", _tool, arguments, raw),))


class AutonomyEndToEndTest(unittest.TestCase):

    def test_new_file_becomes_a_task_that_is_run_and_remembered(self):
        model = RoleModel(
            task_replies=[
                call("FileSystem__ReadFile", path="meeting.txt"),
                call("Memory__Store", text="檔案 meeting.txt：週五下午三點開 M2 進度會議。", kind="summary"),
                ModelReply("已讀取 meeting.txt 並存了摘要。"),
            ],
            chat_replies=[ModelReply("那份檔案是週五下午三點的 M2 會議通知。")],
        )

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            app = Application(model, workspace=workspace, data_dir=Path(tmp) / "data", autonomy=True)
            for component in app.core.components.all():
                if component.tick_interval:
                    component.tick_interval = min(component.tick_interval, 0.05)

            with app:
                (workspace / "meeting.txt").write_text("週五 15:00 M2 進度會議", encoding="utf-8")
                self.assertTrue(wait_until(lambda: any(
                    r.status == TaskStatus.COMPLETED for r in app.tasks.store.list()
                ), timeout=5))
                reply = app.chat("那份檔案講什麼？", timeout=5)

            task = app.tasks.store.list()[0]

        self.assertEqual(task.source, "Workspace.FileAdded")
        self.assertEqual(task.requester, "Attention")
        self.assertEqual(task.result, "已讀取 meeting.txt 並存了摘要。")

        # The task ran under Cognition's narrower identity.
        offered = {t["function"]["name"] for t in model.task_calls[0]["tools"]}
        self.assertEqual(offered, {
            "FileSystem__ReadFile", "FileSystem__ListDir", "Memory__Store", "Memory__Search", "Memory__Timeline", "Tasks__Propose",
            "Perception__Look", "Perception__Listen",
        })
        tool_result = json.loads(model.task_calls[1]["messages"][-1]["content"])
        self.assertEqual(tool_result["value"], "週五 15:00 M2 進度會議")

        # Chat recalled the memory the task stored.
        self.assertEqual(reply, "那份檔案是週五下午三點的 M2 會議通知。")
        chat_messages = model.chat_calls[0]["messages"]
        self.assertEqual([m["role"] for m in chat_messages], ["system", "user"])
        self.assertIn("檔案 meeting.txt", chat_messages[0]["content"])
        self.assertNotIn(TASK_PROMPT, json.dumps(model.chat_calls[0]["messages"], ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
