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
        self.assertEqual(set(agent.GAMES), {"frozen-bubble", "chromium-bsu", "pingus", "xmoto", "supertux",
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
