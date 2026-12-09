"""12-09: Aether's toolbox: modules with their own tests, kept across the workshop VM's fresh boots."""

from __future__ import annotations

import base64
import importlib.util
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.core import AbstractComponent, Result, Schema
from aether.drives.making import CRAFT_FIX_PROMPT, CRAFT_PROMPT, LOOK_PROMPT
from aether.security import Budgets, Risk
from aether.vm.toolbox import ToolboxComponent
from test_m22 import Clock

AGENT = Path(__file__).resolve().parents[1] / "src" / "aether" / "vm" / "agent.py"

FIRST = '''"""Counts the words of a text."""


def count(text):
    return len(text.split())


def test_count():
    assert count("a b c") == 3


def test_empty():
    assert count("") == 1


def main():
    print(count("the moon pulls the tides"))
'''

FIXED = FIRST.replace('assert count("") == 1', 'assert count("") == 0')

SECOND = '''"""How long the sentences of a text are, in words."""
from word_count import count


def lengths(text):
    return [count(s) for s in text.split(".") if s.strip()]


def test_lengths():
    assert lengths("a b. c d e.") == [2, 3]


def main():
    print(lengths("The moon pulls. The tides rise and fall."))
'''


class LocalVM(AbstractComponent):
    """The VM's file and run operations, done by the real guest agent in a folder on this Mac; every request
    starts from an empty workshop, like a fresh boot."""

    name = "VM"

    def __init__(self):
        super().__init__()
        spec = importlib.util.spec_from_file_location("guest_agent_toolbox", AGENT)
        self.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agent)
        self.agent.PYTHON = sys.executable
        self.runs = []

    def define(self, dmz):
        dmz.capability("VM.Run", Schema.struct(name=str, code=str, files=Schema(dict, optional=True)), "run",
                       Risk.MEDIUM)

    def on_request(self, name, params):
        world = Path(tempfile.mkdtemp()).resolve()
        try:
            self.agent.WORLD = str(world)
            self.agent.op_mkdir("workshop")
            for other, source in (params.get("files") or {}).items():
                self.agent.op_write(f"workshop/{other}", base64.b64encode(source.encode()).decode())
            self.agent.op_write(f"workshop/{params['name']}", base64.b64encode(params["code"].encode()).decode())
            value = self.agent.op_run(f"workshop/{params['name']}")
            self.runs.append((sorted(params.get("files") or {}), value))
            return Result.completed(source=self.name, value=value)
        finally:
            shutil.rmtree(world, ignore_errors=True)


class Crafter:
    def __init__(self):
        self.replies = {"craft": [], "fix": []}
        self.seen = []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.seen.append((system, messages[-1]["content"]))
        if system.startswith(CRAFT_PROMPT[:40]):
            return ModelReply(self.replies["craft"].pop(0))
        if system == CRAFT_FIX_PROMPT:
            return ModelReply(self.replies["fix"].pop(0))
        if system.startswith(LOOK_PROMPT[:40]):
            return ModelReply("NOTE: 它數對了。\nNEXT: 無")
        return ModelReply("NONE")


class ToolboxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Crafter()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, craft=True)
        self.vm = LocalVM()
        self.app.core.register(self.vm)
        drives = self.drives = self.app.drives
        drives.clock = self.clock = Clock()
        drives.rng = random.Random(1)
        drives.inner.update(last_user=self.clock(), curiosity_at=self.clock(), integrity_at=self.clock(),
                            awake_since=self.clock())
        self.app.start()
        drives.inner["readings"] = [{"title": "Tides", "note": "the moon pulls the tides", "time": self.clock()}]

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def toolbox(self):
        return self.app.toolbox.request("Toolbox.List", {}).wait(10).value

    def test_a_module_is_tested_fixed_kept_and_used_by_the_next(self):
        self.model.replies["craft"] = [f"TITLE: count words\nNAME: word_count\n```python\n{FIRST}```"]
        self.model.replies["fix"] = [f"```python\n{FIXED}```"]
        made = self.drives.make_something()
        self.assertEqual(made["tests"], [2, 2])
        self.assertEqual(made["tries"], 2)  # a test failed, the model fixed it
        self.assertIn("FAIL test_empty", self.model.seen[1][1])  # the fix saw which test failed
        self.assertTrue(made["kept"])
        self.assertEqual([t["name"] for t in self.toolbox()], ["word_count"])
        self.assertEqual(self.toolbox()[0]["doc"], "Counts the words of a text.")
        note = [r.text for r in self.app.memory.store.recent(10) if r.text.startswith("我寫了一個模組")][0]
        self.assertIn("自己寫的測試通過 2/2，收進工具箱：word_count", note)

        # a later boot, a fresh VM: the kept module comes along and can be imported
        self.drives.inner["readings"].append({"title": "Sentences", "note": "short sentences", "time": self.clock()})
        self.model.replies["craft"] = [f"TITLE: sentence lengths\nNAME: sentences\n```python\n{SECOND}```"]
        made = self.drives.make_something()
        self.assertEqual(made["tests"], [1, 1])
        self.assertIn("word_count.py", self.vm.runs[-1][0])
        self.assertIn("--- main ---\n[3, 5]", self.vm.runs[-1][1]["stdout"])  # it imported word_count
        asked = [system for system, _ in self.model.seen if system.startswith(CRAFT_PROMPT[:40])][-1]
        self.assertIn("- word_count: Counts the words of a text. (2 tests)", asked)

    def test_a_module_whose_tests_fail_is_not_kept(self):
        self.model.replies["craft"] = [f"TITLE: count words\nNAME: word_count\n```python\n{FIRST}```"]
        self.model.replies["fix"] = [f"```python\n{FIRST}```", f"```python\n{FIRST}```"]
        made = self.drives.make_something()
        self.assertFalse(made["ok"])
        self.assertEqual(made["tries"], 3)
        self.assertEqual(self.toolbox(), [])

    def test_improving_keeps_the_old_version(self):
        box = self.app.toolbox
        self.assertTrue(box.request("Toolbox.Keep", {"name": "word_count", "code": FIXED, "tests": 2}).wait(5).ok)
        again = box.request("Toolbox.Keep", {"name": "word_count", "code": FIXED + "\n", "tests": 2}).wait(5)
        self.assertEqual(again.value, {"name": "word_count", "replaced": True, "version": 2})
        self.assertEqual(len(list((self.tmp / "data" / "toolbox" / ".old").iterdir())), 1)
        for bad in ({"name": "../x", "code": "x = 1"}, {"name": "ok", "code": "def ("}):
            self.assertFalse(box.request("Toolbox.Keep", bad).wait(5).ok)

    def test_off_by_default(self):
        from aether.config import settings
        self.assertFalse(settings.CRAFT)
        app = Application(Crafter(), workspace=self.tmp / "ws", data_dir=self.tmp / "off", body=None, vectors=False,
                          budgets=Budgets(()), perception=False, library=False)
        self.assertIsNone(app.toolbox)


if __name__ == "__main__":
    unittest.main()
