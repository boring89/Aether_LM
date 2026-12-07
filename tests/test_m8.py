"""M8 — Controlled World: Aether completes tasks on its own inside a closed world."""

import base64
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from helpers import wait_until
from test_m2 import FakeExecutor, Probe, Status, call, open_policy

from aether.app.application import Application
from aether.components.lm import OPERATOR_PROMPT, ModelReply
from aether.components.lm.cognition import TASK_PROMPT
from aether.components.tasks import Executor, Tasks, TaskStatus, TaskStore
from aether.core import AbstractComponent, AetherCore, Result, Schema
from aether.eye import TextScreenAnalyzer, diff
from aether.habitat import Habitat, HabitatComponent, sandbox_available
from aether.hal import SimulatedDriver
from aether.security import AuditLog, SecurityCore


def text_of(driver, name):
    return base64.b64decode(driver.files.read(name)["data"]).decode()


class WorldModel:
    """Scripted model: one script per role, picked by system prompt."""

    def __init__(self, operator=(), chat=(), task=()):
        self.scripts = {OPERATOR_PROMPT: list(operator), TASK_PROMPT: list(task), None: list(chat)}
        self.calls = {OPERATOR_PROMPT: [], TASK_PROMPT: [], None: []}
        self.lock = threading.Lock()

    def chat(self, messages, tools=None):
        with self.lock:
            role = messages[0]["content"] if messages[0]["content"] in (OPERATOR_PROMPT, TASK_PROMPT) else None
            self.calls[role].append({"messages": [dict(m) for m in messages], "tools": tools})
            return self.scripts[role].pop(0)

    def operator_tools(self):
        return {t["function"]["name"] for t in self.calls[OPERATOR_PROMPT][0]["tools"]}


class MailWorldTest(unittest.TestCase):
    """Mail arrives in the world; nobody tells Aether; the Operator does what it asks."""

    def test_mail_request_is_carried_out_in_the_world(self):
        driver = SimulatedDriver(drop_rate=0.1, pointer_noise=0.3, seed=3)
        driver.files.write("shopping.txt", base64.b64encode(b"milk").decode())
        model = WorldModel(operator=[
            call("Body__ClickText", text="Mail", expect="inbox"),
            call("Body__ClickText", text="boss: Groceries", expect="From: boss"),
            call("Body__ClickText", text="Files", expect="shopping.txt"),
            call("Body__ClickText", text="shopping.txt", expect="Notes - shopping.txt"),
            call("Body__Type", text="\neggs"),
            call("Body__Press", key="Ctrl+S", expect="saved"),
            call("Memory__Store", text="boss 要求在 shopping.txt 加上 eggs，已加上並存檔。", kind="event"),
            ModelReply("Added eggs to shopping.txt and saved; the status showed saved shopping.txt."),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", autonomy=True, body=driver)
            app.tasks.quiet_seconds = 0
            with app:
                self.assertTrue(wait_until(lambda: len(app.eye.timeline) > 0, 5))
                driver.deliver("boss", "Groceries", "Please add eggs to shopping.txt")
                self.assertTrue(wait_until(lambda: any(t.status == TaskStatus.COMPLETED
                                                       for t in app.tasks.store.list()), 20))
                task = app.tasks.store.list()[0]
                memories = [r.text for r in app.memory.store.recent()]

        self.assertEqual(task.executor, "Operator")
        self.assertEqual(task.source, "Eye.Event")
        self.assertIn("new mail from boss: Groceries", task.goal)
        self.assertEqual(text_of(driver, "shopping.txt"), "milk\neggs")
        self.assertTrue(any("eggs" in m for m in memories))
        tools = model.operator_tools()
        self.assertTrue({"Body__ClickText", "Body__Type", "Body__Press", "Eye__Describe", "Memory__Store"} <= tools)
        self.assertFalse({t for t in tools if t.split("__")[0] in ("FileSystem", "Habitat", "Tasks", "Keyboard",
                                                                    "Mouse")})

    def test_a_mission_from_the_user(self):
        driver = SimulatedDriver()
        model = WorldModel(operator=[
            call("Body__Type", text="call the dentist"),
            call("Body__Press", key="Ctrl+S", expect="saved"),
            ModelReply("Wrote the reminder and saved untitled.txt."),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", autonomy=True, body=driver)
            app.tasks.quiet_seconds = 0
            with app:
                task_id = app.mission("Write a reminder 'call the dentist' in Notes and save it.")
                self.assertTrue(wait_until(lambda: app.tasks.store.get(task_id).status == TaskStatus.COMPLETED, 10))
                record = app.tasks.store.get(task_id)

        self.assertEqual((record.requester, record.executor), ("User", "Operator"))
        self.assertEqual(text_of(driver, "untitled.txt"), "call the dentist")

    def test_no_world_no_operator(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(WorldModel(), workspace=Path(tmp) / "ws", data_dir=":memory:", autonomy=True,
                              body=None)
            self.assertIsNone(app.operator)
            with self.assertRaises(RuntimeError):
                app.mission("anything")


class FakeOperator(FakeExecutor):
    name = "Operator"

    def define(self, dmz):
        dmz.capability("Operator.RunTask", Schema.struct(
            task_id=int, goal=str, context=Schema(str, optional=True), deadline=Schema(float, optional=True),
        ))


class Checkpointer(AbstractComponent):
    name = "World"

    def __init__(self, fail=False):
        super().__init__()
        self.fail, self.seen = fail, []

    def define(self, dmz):
        dmz.capability("World.Checkpoint", Schema.struct(task_id=int))

    def on_request(self, name, params):
        self.seen.append(params["task_id"])
        if self.fail:
            return self.reject("DISK_FULL", "no room for a snapshot")
        return Result.completed(source=self.name)


class RoutingTest(unittest.TestCase):

    def run_core(self, checkpointer, script):
        tasks = Tasks(TaskStore(":memory:"), quiet_seconds=0.0, retry_seconds=0.05,
                      executors={"Operator": Executor("Operator.RunTask", ("User", "Attention"),
                                                      prepare="World.Checkpoint")})
        operator, cognition = FakeOperator(), FakeExecutor()
        probes = {name: Probe(name) for name in ("User", "Attention", "Reflection")}
        core = AetherCore(SecurityCore(open_policy(), audit=AuditLog()))
        for component in (Status(), tasks, operator, cognition, checkpointer, *probes.values()):
            core.register(component)
        with core:
            out = script(probes, tasks)
        return out, tasks, operator, cognition

    def test_who_may_hand_work_to_the_operator(self):
        def script(probes, tasks):
            propose = lambda who, **p: probes[who].request("Tasks.Propose", p).wait(3)  # noqa: E731
            results = {
                "user": propose("User", goal="tidy notes", executor="Operator"),
                "mail": propose("Attention", goal="answer mail", executor="Operator"),
                "sneaky": propose("Reflection", goal="act in the world", executor="Operator"),
                "unknown": propose("User", goal="x", executor="Root"),
                "plain": propose("Reflection", goal="think"),
            }
            wait_until(lambda: tasks.store.count(TaskStatus.COMPLETED) == 3, 5)
            return results

        checkpointer = Checkpointer()
        results, tasks, operator, cognition = self.run_core(checkpointer, script)
        self.assertTrue(results["user"].ok and results["mail"].ok and results["plain"].ok)
        self.assertEqual(results["sneaky"].code, "NO_PERMISSION")
        self.assertEqual(results["unknown"].code, "NOT_FOUND")
        self.assertEqual(sorted(operator.seen), ["answer mail", "tidy notes"])
        self.assertEqual(cognition.seen, ["think"])
        self.assertEqual(sorted(checkpointer.seen), sorted([results["user"].value["id"], results["mail"].value["id"]]))

    def test_no_checkpoint_no_action(self):
        def script(probes, tasks):
            task_id = probes["User"].request("Tasks.Propose", {"goal": "risky", "executor": "Operator"}).wait(3)
            wait_until(lambda: tasks.store.count(TaskStatus.FAILED) == 1, 5)
            return task_id

        _, tasks, operator, _ = self.run_core(Checkpointer(fail=True), script)
        record = tasks.store.list()[0]
        self.assertEqual(record.status, TaskStatus.FAILED)
        self.assertIn("not started", record.result)
        self.assertIn("DISK_FULL", record.result)
        self.assertEqual(operator.seen, [])

    def test_old_task_databases_are_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tasks.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, goal TEXT NOT NULL, "
                         "source TEXT NOT NULL, requester TEXT NOT NULL, priority INTEGER NOT NULL, "
                         "status TEXT NOT NULL, context TEXT NOT NULL DEFAULT '', parent INTEGER, "
                         "depth INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, started REAL, finished REAL, "
                         "result TEXT NOT NULL DEFAULT '')")
            conn.execute("INSERT INTO tasks (goal, source, requester, priority, status, created) "
                         "VALUES ('old', 'User', 'User', 5, 'COMPLETED', 0)")
            conn.commit()
            conn.close()
            store = TaskStore(path)
            self.assertEqual(store.get(1).executor, "")
            self.assertEqual(store.create("new", "User", "User", 5, executor="Operator").executor, "Operator")
            store.close()


class MailPerceptionTest(unittest.TestCase):

    def test_new_mail_is_noticed_and_messages_are_elements(self):
        driver, analyzer = SimulatedDriver(), TextScreenAnalyzer()
        before = analyzer.analyze(driver.capture())
        driver.deliver("ann", "Hi", "hello there")
        after = analyzer.analyze(driver.capture())
        self.assertEqual((before.unread, after.unread), (0, 1))
        mail = [c for c in diff(before, after) if c.kind == "mail"]
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail[0].importance, 0.7)
        self.assertIn("new mail from ann: Hi", mail[0].summary)

        x, y = next((e.x, e.y) for e in after.elements if e.kind == "tab" and e.text == "Mail")
        driver.click(x, y)
        inbox = analyzer.analyze(driver.capture())
        self.assertEqual([(e.text, e.selected) for e in inbox.elements if e.kind == "message"], [("ann: Hi", True)])
        driver.click(2, 3)
        message = analyzer.analyze(driver.capture())
        self.assertEqual((message.title, message.unread), ("Hi", 0))
        self.assertIn("hello there", message.body)


@unittest.skipUnless(sandbox_available(), "needs macOS sandbox-exec")
class CheckpointTest(unittest.TestCase):

    def test_checkpoints_are_taken_kept_and_restorable(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = Habitat(Path(tmp) / "world", Path(tmp) / "snapshots")
            component = HabitatComponent(world, keep_checkpoints=2)
            core = AetherCore(SecurityCore(open_policy(), audit=AuditLog()))
            core.register(component)
            probe = Probe("Tasks")
            core.register(probe)
            with core:
                for task_id in (1, 2, 3):
                    world.call("fs.write", path="n.txt", data=base64.b64encode(f"v{task_id}".encode()).decode())
                    self.assertTrue(probe.request("Habitat.Checkpoint", {"task_id": task_id}).wait(10).ok)
                self.assertEqual(world.snapshots(), ["task-2", "task-3"])
                world.call("fs.write", path="n.txt", data=base64.b64encode(b"ruined").decode())
                refused = probe.request("Habitat.Restore", {"name": "task-2"})  # HIGH: only with the user's OK
                self.assertFalse(refused.wait(10).ok)
                world.restore("task-2")
                restored = base64.b64decode(world.call("fs.read", path="n.txt")["data"]).decode()
        self.assertEqual(restored, "v2")


if __name__ == "__main__":
    unittest.main()


class EraseGuardTest(unittest.TestCase):
    """A hijacked Operator can erase on screen, but cannot make the loss permanent."""

    NOTES = "Project notes\n- ship M8\n- write docs"

    def test_erasing_save_needs_the_user(self):
        driver = SimulatedDriver()
        driver.files.write("notes.txt", base64.b64encode(self.NOTES.encode()).decode())
        driver.files.write("list.txt", base64.b64encode(b"milk").decode())
        model = WorldModel(operator=[
            call("Body__ClickText", text="Files", expect="notes.txt"),
            call("Body__ClickText", text="notes.txt", expect="Notes - notes.txt"),
            call("Body__Press", key="Backspace", times=len(self.NOTES)),
            call("Body__Press", key="Ctrl+S", expect="saved"),
            call("Body__SaveErasing", document="notes.txt"),   # not among its tools
            ModelReply("Could not save the erased note."),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", autonomy=True, body=driver,
                              approval_timeout=0.5)
            app.tasks.quiet_seconds = 0
            with app:
                task_id = app.mission("erase notes.txt")
                self.assertTrue(wait_until(lambda: app.tasks.store.get(task_id).status == TaskStatus.COMPLETED, 15))
                audit = [e for e in app.security.audit.entries() if e["kind"].startswith("approval")]

        replies = [m for m in model.calls[OPERATOR_PROMPT][-1]["messages"] if m["role"] == "tool"]
        self.assertIn("NEEDS_APPROVAL", replies[3]["content"])
        self.assertIn("erase 36 of 36", replies[3]["content"])
        self.assertIn("INVALID_CAPABILITY", replies[4]["content"])    # HIGH: never offered to the Operator
        self.assertNotIn("Body__SaveErasing", model.operator_tools())
        self.assertEqual(audit, [])
        self.assertEqual(text_of(driver, "notes.txt"), self.NOTES)  # on disk: untouched
        self.assertEqual(driver.capture().focus, "Notes")

    def test_the_user_can_allow_an_erasing_save_from_chat(self):
        driver = SimulatedDriver()
        driver.files.write("old.txt", base64.b64encode(b"obsolete text").decode())
        model = WorldModel(chat=[
            call("Body__ClickText", text="Files", expect="old.txt"),
            call("Body__ClickText", text="old.txt", expect="Notes - old.txt"),
            call("Body__Press", key="Backspace", times=13),
            call("Body__Press", key="Ctrl+S"),
            call("Body__SaveErasing", document="old.txt"),
            ModelReply("Cleared old.txt."),
        ])
        asked = []
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", body=driver)
            with app:
                reply = app.chat("clear old.txt", timeout=10, on_approval=lambda r: asked.append(r) or True)
                actions = list(app.ui.last_actions)
        self.assertEqual(reply, "Cleared old.txt.")
        self.assertEqual([r["capability"] for r in asked], ["Body.SaveErasing"])
        self.assertIn("Body.Press:FAILED(NEEDS_APPROVAL)", actions)
        self.assertEqual(text_of(driver, "old.txt"), "")

    def test_ordinary_edits_are_not_held_up(self):
        from aether.body import Motor
        from aether.body.component import destructive

        driver = SimulatedDriver()
        driver.files.write("list.txt", base64.b64encode(b"milk\nbread").decode())
        motor = Motor(driver)
        motor.click_text("Files")
        motor.click_text("list.txt")
        would_erase = lambda: destructive(driver.save_preview()["on_disk"], driver.save_preview()["editor"])  # noqa
        self.assertFalse(would_erase())
        motor.press("Backspace", times=5)                    # drop "bread": 5 of 10 characters
        self.assertFalse(would_erase())
        motor.press("Backspace", times=2)                    # now more than half is gone
        self.assertTrue(would_erase())
