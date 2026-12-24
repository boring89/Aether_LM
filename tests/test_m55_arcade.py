"""M55: the arcade in the guest agent (her controller against a screen) and the program it runs."""

import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from aether.vm import arcade

AGENT = Path(__file__).resolve().parents[1] / "src" / "aether" / "vm" / "agent.py"


def load_agent():
    spec = importlib.util.spec_from_file_location("guest_agent_m55", AGENT)
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


class FakeScreen:
    """A 64x48 screen at step 4 (16x12): a red dot that moves one column a grab, from the left."""

    def __init__(self):
        self.x = 0
        self.events = []

    def grab(self, step):
        w, h = 16, 12
        rgb = bytearray(w * h * 3)
        i = (5 * w + min(self.x, w - 1)) * 3
        rgb[i] = 255
        self.x += 1
        return bytes(rgb), w, h

    def key(self, name, down):
        self.events.append((name, down))


class ShrinkTest(unittest.TestCase):
    def test_bgrx_rows_become_rgb_every_step(self):
        agent = load_agent()
        width, height, bpl = 8, 4, 8 * 4 + 4   # a padded row
        data = bytearray(bpl * height)
        for y in range(height):
            for x in range(width):
                o = y * bpl + x * 4
                data[o:o + 4] = bytes((x, y, 100 + x, 0))   # B, G, R, X
        rgb, w, h = agent.shrink(bytes(data), width, height, bpl, 2)
        self.assertEqual((w, h), (4, 2))
        pixel = lambda px, py: tuple(rgb[(py * w + px) * 3:(py * w + px) * 3 + 3])
        self.assertEqual(pixel(0, 0), (100, 0, 0))
        self.assertEqual(pixel(3, 1), (106, 2, 6))   # column 6, row 2


class KeysTest(unittest.TestCase):
    def test_only_allowed_keys_and_at_most_six(self):
        agent = load_agent()
        keys, problem = agent.arcade_keys('["Left", "space", "rm -rf", 3]', agent.ARCADE_KEYS)
        self.assertEqual(keys, {"Left", "space"})
        self.assertIn("rm -rf", problem)
        self.assertEqual(agent.arcade_keys("nonsense", agent.ARCADE_KEYS), (set(), "not a JSON list"))
        many = json.dumps(list("abcdefghij"))
        self.assertEqual(len(agent.arcade_keys(many, agent.ARCADE_KEYS)[0]), agent.ARCADE_HELD)

    def test_the_games_argv_is_fixed_and_known(self):
        agent = load_agent()
        self.assertEqual(set(agent.ARCADE_GAMES), {"frozen-bubble", "chromium-bsu", "pingus", "xmoto", "supertux",
                                            "hedgewars"})
        with self.assertRaises(agent.Fault):
            agent.GAME.start("bash")
        self.assertEqual(set(arcade.KEYS), set(agent.ARCADE_KEYS))

    def test_a_request_cannot_reach_the_test_hooks(self):
        agent = load_agent()
        seen = {}
        agent.OPS["arcade.run"] = lambda **params: seen.update(params) or {}

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def makefile(self, mode):
                import io

                class Stream(io.BytesIO):
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False
                return Stream(json.dumps({"id": 1, "op": "arcade.run",
                                          "params": {"path": "a.py", "_screen": "x", "_sleep": 1}}).encode() + b"\n")
        agent.serve(Conn())
        self.assertEqual(seen, {"path": "a.py"})


class RunTest(unittest.TestCase):
    """op_arcade with a fake screen and a real controller process (the program built by arcade.program)."""

    def setUp(self):
        self.agent = load_agent()
        self.world = Path(tempfile.mkdtemp()).resolve()
        self.agent.WORLD = str(self.world)
        self.agent.PYTHON = sys.executable
        (self.world / "arcade").mkdir()

    def tearDown(self):
        shutil.rmtree(self.world, ignore_errors=True)

    def run_controller(self, code, **kw):
        (self.world / "arcade" / "c.py").write_text(arcade.program(code))
        self.screen = FakeScreen()
        return self.agent.op_arcade("arcade/c.py", _screen=self.screen, **kw)

    def test_it_follows_the_dot_and_lets_every_key_up(self):
        code = '''
def act(frame, memory):
    dots = frame.find((255, 0, 0), tol=10, step=1)
    memory["n"] = memory.get("n", 0) + 1
    print("seen", dots[:1])
    if not dots:
        return []
    return ["Right"] if dots[0][0] >= 8 else ["Left"]
'''
        done = self.run_controller(code, seconds=1.5, fps=20)
        self.assertGreater(done["ticks"], 10)
        self.assertEqual(done["ended"], "time")
        self.assertIn(("Left", True), self.screen.events)
        self.assertIn(("Right", True), self.screen.events)
        self.assertEqual(self.screen.events[-1], ("Right", False))   # released at the end
        self.assertIn("seen", done["stderr"])                          # print() went to the log
        self.assertEqual(done["keys_used"]["Left"], 1)
        self.assertTrue(done["timeline"])

    def test_errors_and_bad_keys_are_reported_not_fatal(self):
        code = '''
def act(frame, memory):
    if frame.tick % 2:
        raise ValueError("odd tick")
    return ["space", "Delete"]
'''
        done = self.run_controller(code, seconds=1, fps=10)
        self.assertEqual(done["ended"], "time")
        self.assertIn("ValueError", done["stderr"])
        self.assertTrue(any("Delete" in p for p in done["problems"]))
        self.assertNotIn(("Delete", True), self.screen.events)

    def test_a_controller_that_dies_ends_the_run(self):
        done = self.run_controller("import sys\ndef act(frame, memory):\n    sys.exit(3)\n", seconds=5, fps=10)
        self.assertEqual(done["ended"], "controller exited")
        self.assertLess(done["seconds"], 3)

    def test_a_slow_controller_is_late_not_stuck(self):
        code = "import time\ndef act(frame, memory):\n    time.sleep(0.5)\n    return ['Up']\n"
        done = self.run_controller(code, seconds=1.5, fps=10)
        self.assertGreater(done["late"], 0)
        self.assertLess(done["seconds"], 3)

    def test_no_game_no_run(self):
        (self.world / "arcade" / "c.py").write_text(arcade.program("def act(frame, memory):\n    return []\n"))
        with self.assertRaises(self.agent.Fault) as raised:
            self.agent.op_arcade("arcade/c.py")
        self.assertEqual(raised.exception.code, "NO_GAME")


class ControllerTextTest(unittest.TestCase):
    def test_the_last_block_with_act(self):
        text = "x\n```python\nprint(1)\n```\n```python\ndef act(frame, memory):\n    return ['Left']\n```"
        self.assertIn("return ['Left']", arcade.controller(text))
        self.assertIsNone(arcade.controller("```python\nprint(1)\n```"))
        self.assertIsNone(arcade.controller("```python\ndef act(f, m):\n" + "#" * 9000 + "\n```"))


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------- the host: the desk and the drive

import random
import base64 as _b64

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.core import AbstractComponent, Schema
from aether.drives import arcade as arcade_drive
from aether.security import Budgets, Risk
from aether.vm.desktop import GAMES, Desk, Refused
from test_m22 import Clock


class FakeGuest:
    """The guest's ops a game needs, for Desk: a game that runs, a screen, arcade.run's report."""

    def __init__(self, start_fails=False):
        self.calls, self.files, self.game, self.start_fails = [], {}, None, start_fails

    def call(self, op, **params):
        self.calls.append((op, params))
        if op == "game.start":
            self.game = None if self.start_fails else params["name"]
            return {}
        if op == "game.status":
            return {"game": self.game, "exited": 1 if self.start_fails else None}
        if op == "game.stop":
            self.game = None
            return {}
        if op == "display.capture":
            return {"png": "", "width": 1024, "height": 768, "frame": len(self.calls), "focus": "SuperTux",
                    "pointer": [0, 0]}
        if op == "fs.write":
            self.files[params["path"]] = _b64.b64decode(params["data"]).decode()
            return {}
        if op == "arcade.run":
            return {"ticks": 150, "seconds": 15.0, "fps": 10.0, "late": 0, "ended": "time",
                    "keys_used": {"Right": 2, "space": 5}, "timeline": [], "problems": {}, "stderr": "hi\n"}
        return {}


class DeskGameTest(unittest.TestCase):
    def desk(self, arcade_on=True):
        return Desk(reader=lambda png, w, h: [("Start Game", 400, 300, 120)], sleep=lambda s: None, arcade=arcade_on)

    def test_games_only_with_the_arcade_on(self):
        with self.assertRaises(Refused):
            self.desk(False).serve(FakeGuest(), "open", {"app": "supertux"})
        guest = FakeGuest()
        opened = self.desk().serve(guest, "open", {"app": "supertux"})
        self.assertNotIn("error", opened)
        self.assertIn(("game.start", {"name": "supertux"}), guest.calls)

    def test_a_game_that_exits_at_once_is_not_open(self):
        opened = self.desk().serve(FakeGuest(start_fails=True), "open", {"app": "pingus"})
        self.assertEqual(opened["error"], "NOT_OPEN")

    def test_run_writes_the_program_and_reports(self):
        desk, guest = self.desk(), FakeGuest()
        with self.assertRaises(Refused):
            desk.serve(guest, "run", {"code": "def act(frame, memory):\n    return []\n"})   # no game open
        desk.serve(guest, "open", {"app": "supertux"})
        with self.assertRaises(Refused):
            desk.serve(guest, "run", {"code": "print('no act')"})
        with self.assertRaises(Refused):
            desk.serve(guest, "run", {"code": "def act(f, m): return []", "seconds": 60})
        out = desk.serve(guest, "run", {"code": "def act(frame, memory):\n    return ['Right']\n", "seconds": 15})
        self.assertEqual(out["run"]["ended"], "time")
        self.assertIn("return ['Right']", guest.files["arcade/supertux.py"])
        self.assertIn("_main()", guest.files["arcade/supertux.py"])
        self.assertIn(("arcade.run", {"path": "arcade/supertux.py", "seconds": 15, "fps": 10}), guest.calls)

    def test_game_keys_in_a_game_only_and_close_stops_it(self):
        desk, guest = self.desk(), FakeGuest()
        with self.assertRaises(Refused):
            desk.serve(guest, "key", {"key": "Left"})
        desk.serve(guest, "open", {"app": "supertux"})
        desk.serve(guest, "key", {"key": "Left"})
        self.assertIn(("hid.key", {"key": "Left"}), guest.calls)
        desk.serve(guest, "close", {})
        self.assertIn(("game.stop", {}), guest.calls)

    def test_the_agent_maps_the_new_keys(self):
        agent = load_agent()
        for key in ("Left", "Right", "Up", "Down", "Space"):
            self.assertIn(key, agent.KEYS)
        self.assertEqual(set(GAMES), set(agent.ARCADE_GAMES))


class FakeArcade(AbstractComponent):
    """VM.Desktop for the drive: a game that opens, a screen, runs that report."""

    name = "VM"

    def __init__(self):
        super().__init__()
        self.requests, self.boots, self.refuse_open = [], 1, False

    def define(self, dmz):
        opt = lambda t: Schema(t, optional=True)  # noqa: E731
        dmz.capability("VM.Desktop", Schema.struct(action=str, app=opt(str), key=opt(str), text=opt(str),
                                                   occurrence=opt(int), element=opt(int), scene=opt(int),
                                                   code=opt(str), seconds=opt(int), names=opt(int), file=opt(str),
                                                   seed=opt(dict), path=opt(str)), "desktop", Risk.MEDIUM)

    def screen(self):
        return {"focus": "SuperTux", "lines": [{"text": "Start Game", "x": 0, "y": 0, "w": 0}]}

    def on_request(self, name, params):
        self.requests.append(dict(params))
        action = params["action"]
        if action == "open" and self.refuse_open:
            return self.reject("AGENT_UNAVAILABLE", "no VM")
        value = {"screen": self.screen(), "boots": self.boots}
        if action == "run":
            value["run"] = {"ticks": 150, "seconds": 15.0, "fps": 10.0, "late": 0, "ended": "time",
                            "keys_used": {"Right": 3}, "problems": {}, "stderr": "tick 0 ok\n"}
        from aether.core import Result
        return Result.completed(source=self.name, value=value)


class Gamer:
    """The model: a menu reply, then scripted steps; notes at the end."""

    def __init__(self, menu="GAME: supertux\nWHY: jumping looks fun"):
        self.menu, self.steps, self.prompts = menu, [], []

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        self.prompts.append(messages)
        if system.startswith("You are Aether. It is time to play"):
            return ModelReply(self.menu)
        if system.startswith("You are Aether, playing"):
            return ModelReply(self.steps.pop(0) if self.steps else "QUIT")
        if system.startswith("You are Aether. You just played"):
            return ModelReply("Start Game with Enter. My controller runs right.\nFELT: 跑得還不錯，但常掉下去。")
        return ModelReply("ok")


class ArcadeDriveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Gamer()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.vm = FakeArcade()
        self.app.core.register(self.vm)
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.tick_interval = 3600
        drives.clock = self.clock
        drives.rng = random.Random(5)
        drives.arcade_on = True
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        drives.should_sleep = lambda away: False
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_she_picks_steps_in_runs_her_controller_and_keeps_notes(self):
        self.model.steps = ["THINK: start\nKEY Enter",
                            "THINK: run right\nRUN 15\n```python\ndef act(frame, memory):\n    return ['Right']\n```",
                            "QUIT"]
        self.assertIn("arcade", self.drives._games())
        result = self.drives._play_arcade()
        self.assertEqual((result["name"], result["runs"], result["why"]), ("supertux", 1, "jumping looks fun"))
        actions = [r["action"] for r in self.vm.requests]
        self.assertEqual(actions, ["open", "key", "run", "close"])
        self.assertEqual(self.vm.requests[0]["app"], "supertux")
        self.assertEqual(self.vm.requests[2]["seconds"], 15)
        state = self.drives.inner["play"]["arcade"]
        self.assertEqual(state["choices"][-1]["game"], "supertux")
        mine = state["games"]["supertux"]
        self.assertEqual((mine["sessions"], mine["runs"]), (1, 1))
        self.assertIn("return ['Right']", mine["code"])
        self.assertIn("Start Game with Enter", mine["notes"])
        self.assertEqual(mine["felt"], "跑得還不錯，但常掉下去。")
        self.assertIn("SuperTux", result["memory"])
        # her run's report came back to her in the next step
        third = self.model.prompts[3][1]["content"]
        self.assertIn("keys pressed: Right x3", third)
        self.assertIn("your log (last lines): tick 0 ok", third)

    def test_the_menu_shows_her_record_and_a_bad_pick_falls_back(self):
        state = self.drives._arcade()
        state["games"]["pingus"] = {"sessions": 2, "felt": "好難", "runs": 0, "code": None, "notes": "", "last": None}
        self.model.menu = "I would like the penguin one."
        game, why = self.drives._choose_game(state)
        self.assertNotEqual(game, "pingus")   # the least played, never the one she played twice
        menu = self.model.prompts[-1][0]["content"]
        self.assertIn("You played it 2 times; last time: 好難.", menu)
        self.assertIn("You have not played it yet.", menu)
        self.assertEqual(arcade_drive.pick_game("GAME: X-Moto"), "xmoto")
        self.assertEqual(arcade_drive.pick_game("GAME: frozen-bubble"), "frozen-bubble")

    def test_a_game_that_does_not_open_is_no_session(self):
        self.vm.refuse_open = True
        self.assertIsNone(self.drives._play_arcade())
        self.assertNotIn("supertux", self.drives.inner["play"]["arcade"]["games"].get("supertux", {}).get("x", ""))
        self.assertEqual(self.drives.inner["play"]["arcade"]["games"]["supertux"]["sessions"], 0)

    def test_runs_are_capped_and_a_run_without_code_is_told(self):
        run = "RUN 10\n```python\ndef act(frame, memory):\n    return []\n```"
        self.model.steps = ["RUN 10"] + [run] * 6
        result = self.drives._play_arcade()
        self.assertEqual(result["runs"], self.drives.arcade_runs)
        texts = "\n".join(p[1]["content"] for p in self.model.prompts if p[0]["content"].startswith("You are Aether, playing"))
        self.assertIn("write the controller in a ```python block", texts)
        self.assertIn("no runs left this session", texts)

    def test_off_unless_on(self):
        self.drives.arcade_on = False
        self.assertNotIn("arcade", self.drives._games())


class AgentNamesTest(unittest.TestCase):
    """12-24: the arcade table was first called GAMES, the name of the stories' folder further up; the second
    assignment won, and every text adventure failed with 'expected str ... not dict' once the image was in."""

    def test_no_top_level_name_is_assigned_twice(self):
        import ast
        from pathlib import Path
        tree = ast.parse(Path(__file__).resolve().parents[1].joinpath("src/aether/vm/agent.py").read_text())
        seen, twice = set(), []
        for node in tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] \
                if isinstance(node, ast.AnnAssign) else []
            for t in targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    (twice.append(t.id) if t.id in seen else seen.add(t.id))
        self.assertEqual(twice, [])

    def test_the_story_folder_is_a_path(self):
        agent = load_agent()
        self.assertIsInstance(agent.GAMES, str)
        self.assertTrue(agent.GAMES.endswith("/games"))
