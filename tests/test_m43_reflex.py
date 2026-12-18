"""M43 reflex games: her controller plays on its own in the VM, the better one is kept, levels go up."""

import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

from aether.drives import reflex_games
from test_m30 import Base

CHASE = '''def act(s):
    if not s["fruits"]:
        return "stay"
    f = min(s["fruits"], key=lambda f: f["y"])
    t = f["x"] + f["vx"] * (f["y"] / -f["vy"])
    return "left" if t < s["x"] - 0.3 else "right" if t > s["x"] + 0.3 else "stay"
'''
STAY = 'def act(s):\n    return "stay"\n'
BROKEN = 'def act(s):\n    return 1 / 0\n'


class GamesTest(unittest.TestCase):
    def test_a_good_controller_beats_doing_nothing(self):
        ns = {}
        exec(CHASE, ns)
        for level in (1, 5):
            good = reflex_games.play("catch", level, range(3), ns["act"])
            idle = reflex_games.play("catch", level, range(3), lambda s: "stay")
            self.assertGreater(sum(r["score"] for r in good), sum(r["score"] for r in idle))
        crash = reflex_games.play("lander", 1, [1], lambda s: 1 / 0)
        self.assertEqual(crash[0]["score"], 0.0)
        self.assertIn("ZeroDivisionError", crash[0]["error"])

    def test_same_seed_same_game(self):
        a = reflex_games.play("lander", 3, [7], lambda s: {"main": int(s["vy"] < -2), "side": 0})
        b = reflex_games.play("lander", 3, [7], lambda s: {"main": int(s["vy"] < -2), "side": 0})
        self.assertEqual(a, b)


class ReflexTurnTest(Base):
    def setUp(self):
        super().setUp()
        drives = self.drives
        drives.reflex_on = True
        self.ran = []
        real = drives.request

        def request(cap, params):
            if cap != "VM.Run":
                return real(cap, params)
            self.ran.append(params)
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / params["name"]
                path.write_text(params["code"])
                p = subprocess.run([sys.executable, "-I", str(path)], capture_output=True, text=True, timeout=60)
            done = types.SimpleNamespace(ok=True, value={"code": p.returncode, "stdout": p.stdout,
                                                        "stderr": p.stderr})
            return types.SimpleNamespace(wait=lambda t=None: done)
        drives.request = request
        drives._can = lambda cap: True

    def reply(self, code):
        self.model.chat = lambda messages, tools=None: types.SimpleNamespace(
            content=f"```python\n{code}```\nPLAN: follow the lowest fruit")

    def test_the_better_controller_is_kept_and_the_level_rises(self):
        drives = self.drives
        self.assertIn("reflex", drives._games())
        drives._play()["reflex"] = {"turn": 0, "games": {}}  # catch comes first (sorted)
        self.reply(STAY)
        first = drives._play_reflex()
        self.assertEqual((first["name"], first["kept"]), ("catch", True))
        mine = drives._play()["reflex"]["games"]["catch"]
        drives._play()["reflex"]["turn"] = 0
        self.reply(CHASE)
        better = drives._play_reflex()
        self.assertTrue(better["kept"])
        self.assertGreater(better["fixed"], first["fixed"])
        self.assertEqual(mine["code"], CHASE)
        drives._play()["reflex"]["turn"] = 0
        self.reply(STAY)
        worse = drives._play_reflex()
        self.assertFalse(worse["kept"])
        self.assertEqual(mine["code"], CHASE)  # the worse one is not kept
        self.assertIn("沒比我留下的那個", worse["memory"])
        for _ in range(2):  # an average of 80 twice in a row: up a level
            drives._play()["reflex"]["turn"] = 0
            self.reply(CHASE)
            last = drives._play_reflex()
        self.assertTrue(last["up"])
        self.assertEqual((mine["level"], mine["best"]), (2, None))

    def test_a_broken_controller_scores_nothing_and_she_sees_why(self):
        drives = self.drives
        drives._play()["reflex"] = {"turn": 1, "games": {}}  # lander
        self.reply(BROKEN)
        out = drives._play_reflex()
        self.assertEqual((out["name"], out["average"], out["errors"]), ("lander", 0.0, 7))
        prompts = []
        self.model.chat = lambda messages, tools=None: prompts.append(messages[0]["content"]) or \
            types.SimpleNamespace(content="no code")
        drives._play()["reflex"]["turn"] = 1
        self.assertIsNone(drives._play_reflex())  # no code: nothing ran, the turn comes back
        self.assertIn("ZeroDivisionError", prompts[0])
        self.assertEqual(len(self.ran), 1)


if __name__ == "__main__":
    unittest.main()
