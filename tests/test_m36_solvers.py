import contextlib
import io
import random
import unittest

import aether.drives.play as play_module
from aether.core import Result
from aether.drives import puzzles
from test_m30 import Base

SOLVER = "```python\nimport re\nprint(sum(int(x) for x in re.findall(r'\\d+', PUZZLE)))\n```\nANSWER: PROGRAM"


def add_puzzle(a, b, times=False):
    answer = a * b if times else a + b
    words = "Multiply" if times else "Add"
    return puzzles.Puzzle("number", 1, f"{words}: {a} {b}", str(answer), puzzles._number_check(answer))


class KeptSolverTest(Base):
    def setUp(self):
        super().setUp()
        self.real_make = puzzles.make
        self.next = [add_puzzle(4, 9), add_puzzle(20, 22), add_puzzle(3, 4, times=True)]
        play_module.puzzles.make = lambda rng, kind, level: self.next.pop(0)
        real = self.vm.on_request

        def run_for_real(name, params):
            if name != "VM.Run":
                return real(name, params)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                exec(params["code"], {})  # test code only: the real VM is a separate machine
            return Result.completed(source=self.vm.name, value={"code": 0, "stdout": out.getvalue(), "stderr": ""})
        self.vm.on_request = run_for_real
        self.model.puzzle_reply = SOLVER
        self.calls = 0
        chat = self.model.chat

        def counting(messages, tools=None):
            if messages[0]["content"].startswith(play_module.PUZZLE_PROMPT.split("{")[0]):
                self.calls += 1
                self.systems = getattr(self, "systems", []) + [messages[0]["content"]]
            return chat(messages, tools)
        self.model.chat = counting

    def tearDown(self):
        play_module.puzzles.make = self.real_make
        super().tearDown()

    def test_a_program_that_reads_the_puzzle_is_kept_and_tried_first(self):
        drives = self.drives
        first = drives._solve_puzzle()
        self.assertTrue(first["good"] and first["saved"])
        self.assertIn("我把這個程式留下來", first["memory"])
        second = drives._solve_puzzle()
        self.assertTrue(second["good"] and second["kept"])
        self.assertEqual(self.calls, 1)  # the kept program answered: no model call
        self.assertIn("用我留下的程式", second["memory"])
        self.model.puzzle_reply = "ANSWER: 12"
        third = drives._solve_puzzle()  # the kept program adds, the puzzle multiplies
        self.assertTrue(third["good"])
        self.assertFalse(third["kept"])
        self.assertIn("which is wrong", self.systems[-1])
        self.assertIn("re.findall", self.systems[-1])
        kept = drives._play()["puzzle"]["solvers"]["number"]
        self.assertEqual((kept["won"], kept["lost"]), (2, 1))

    def test_the_exam_uses_what_is_kept_but_keeps_nothing(self):
        drives = self.drives
        tried = drives.attempt_puzzle(add_puzzle(1, 2), learn=False)
        self.assertTrue(tried["right"])
        self.assertFalse(tried["saved"])
        self.assertNotIn("number", drives._play()["puzzle"].get("solvers", {}))

    def test_a_program_that_copies_the_numbers_is_not_kept(self):
        self.model.puzzle_reply = "```python\nprint(4 + 9)\n```\nANSWER: PROGRAM"
        result = self.drives._solve_puzzle()
        self.assertTrue(result["good"])
        self.assertFalse(result["saved"])


if __name__ == "__main__":
    unittest.main()
