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
        self.drives._fresh_puzzles = lambda kind, level: [add_puzzle(7, 8), add_puzzle(30, 1)]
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
        kept = drives._play()["puzzle"]["solvers"]["number"][0]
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


    # 12-27: of 15 right programs only 2 were kept, as 13 copied the numbers in; and one kept for a single
    # puzzle went 1 right, 2 wrong. Now: a fresh-puzzle check, one more turn to write a general program,
    # and two versions per kind.

    def distilling(self, reply):
        chat = self.model.chat

        def answer(messages, tools=None):
            if messages[0]["content"].startswith(play_module.DISTILL_PROMPT.split("{")[0]):
                self.distilled = getattr(self, "distilled", 0) + 1
                return _reply(reply)
            return chat(messages, tools)
        self.model.chat = answer

    def test_a_right_answer_gets_one_more_turn_to_become_a_program(self):
        self.model.puzzle_reply = "```python\nprint(4 + 9)\n```\nANSWER: PROGRAM"
        self.distilling(SOLVER)
        result = self.drives._solve_puzzle()
        self.assertTrue(result["good"] and result["saved"])
        self.assertEqual(self.distilled, 1)
        self.assertIn("re.findall", self.drives._solvers("number")[0]["code"])

    def test_a_program_that_fails_fresh_puzzles_is_not_kept(self):
        self.drives._fresh_puzzles = lambda kind, level: [add_puzzle(3, 4, times=True)]
        self.distilling(SOLVER)
        result = self.drives._solve_puzzle()
        self.assertTrue(result["good"])
        self.assertFalse(result["saved"])
        self.assertEqual(self.drives._solvers("number"), [])

    def test_two_versions_are_kept_and_the_second_answers_when_the_first_fails(self):
        drives = self.drives
        times = "```python\nimport re, math\nprint(math.prod(int(x) for x in re.findall(r'\\d+', PUZZLE)))\n```"
        drives._play()["puzzle"]["solvers"] = {"number": [
            {"code": times.split("\n", 1)[1].rsplit("```", 1)[0], "won": 3, "lost": 0, "level": 1},
            {"code": SOLVER.split("\n", 1)[1].rsplit("```", 1)[0], "won": 1, "lost": 0, "level": 1}]}
        result = drives._solve_puzzle()  # 4 + 9: the multiplier fails, the adder answers
        self.assertTrue(result["good"] and result["kept"])
        self.assertEqual(self.calls, 0)
        kept = drives._solvers("number")
        self.assertEqual([(s["won"], s["lost"]) for s in kept], [(3, 1), (2, 0)])

    def test_an_old_single_program_is_read_as_a_list(self):
        self.drives._play()["puzzle"]["solvers"] = {"number": {"code": "print(1)", "won": 1, "lost": 0}}
        self.assertEqual(self.drives._solvers("number")[0]["code"], "print(1)")
        self.assertIsInstance(self.drives._play()["puzzle"]["solvers"]["number"], list)


def _reply(text):
    from aether.components.lm.base import ModelReply
    return ModelReply(text)


if __name__ == "__main__":
    unittest.main()
