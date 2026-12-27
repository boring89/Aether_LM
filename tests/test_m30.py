"""M30: play (puzzles, text adventures, chess), the self-quiz, and writing (notebook, essay, letters)."""

from __future__ import annotations

import random
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.core import AbstractComponent, Result, Schema
from aether.drives import play as play_module
from aether.drives import puzzles
from aether.drives.play import CHESS_PROMPT, PUZZLE_PROMPT, STORY_NOTES_PROMPT, STORY_PROMPT
from aether.drives.quiz import ANSWER_PROMPT, ASK_PROMPT, JUDGE_PROMPT
from aether.drives.writing import ESSAY_PROMPT, LETTER_PROMPT
from aether.security import Budgets, Risk
from test_m22 import Clock


class FakeVM(AbstractComponent):
    """Answers like the guest agent: programs, a little story, and a chess game that ends in a mate."""
    name = "VM"

    def __init__(self):
        super().__init__()
        self.runs, self.sent, self.starts, self.chess_calls = [], [], [], []
        self.lose_game_once = False
        self.judging, self.judged = None, []  # move -> centipawns it loses; None: an agent without the review
        self.story_down = 0

    def define(self, dmz):
        dmz.capability("VM.Run", Schema.struct(name=str, code=str), "run", Risk.MEDIUM)
        dmz.capability("VM.Story", Schema.struct(action=str, game=Schema(str, optional=True),
                                                 command=Schema(str, optional=True),
                                                 seed=Schema(int, optional=True),
                                                 commands=Schema(list, optional=True)), "story", Risk.LOW)
        dmz.capability("VM.Chess", Schema.struct(moves=Schema(list), skill=Schema(int, optional=True),
                                                 engine=Schema(bool, optional=True),
                                                 judge=Schema(int, optional=True)), "chess", Risk.LOW)

    def on_request(self, name, params):
        if name == "VM.Run":
            self.runs.append(params["code"])
            out = "5\n" if "print(2 + 3)" in params["code"] else ""
            return Result.completed(source=self.name, value={"code": 0, "stdout": out, "stderr": ""})
        if name == "VM.Story":
            action = params["action"]
            self.story_requests = getattr(self, "story_requests", 0) + 1
            if self.story_down:
                self.story_down -= 1
                return self.reject("EIO", "Input/output error")
            if action == "games":
                return Result.completed(source=self.name, value={"games": ["Advent.z5", "shade.z5"]})
            if action == "start":
                self.starts.append((params["game"], params.get("seed")))
                return Result.completed(source=self.name, value={"text": "At End Of Road   Score: 0\nA road.\n>"})
            if action == "replay":
                self.starts.append((params["game"], params.get("seed")))
                self.sent.extend(params.get("commands") or [])
                return Result.completed(source=self.name, value={"text": f"Score: {len(self.sent) * 5}\n>"})
            if action == "send":
                if self.lose_game_once:
                    self.lose_game_once = False
                    return self.reject("NO_GAME", "no game is running")
                self.sent.append(params["command"])
                if getattr(self, "misunderstood", False):  # a new error each time, the move counter still
                    return Result.completed(source=self.name, value={
                        "text": f"Well House   Score: 36   Moves: 30\nI only understood you as far as {params['command']}"
                                f" #{len(self.sent)}.\n>", "running": True})
                if getattr(self, "stuck", False):
                    return Result.completed(source=self.name, value={"text": "Score: 0\nNothing happens.\n>",
                                                                     "running": True})
                return Result.completed(source=self.name, value={
                    "text": f"Score: {len(self.sent) * 5}\nYou {params['command']}.\n>", "running": True})
        if name == "VM.Chess" and params.get("judge"):
            if self.judging is None:  # a guest agent from before the review
                return self.reject("UNKNOWN_OP", "unknown op 'chess.review'")
            move = params["moves"][-1]
            self.judged.append(move)
            after = -self.judging.get(move, 0)  # white's score after white's move
            return Result.completed(source=self.name, value={"evals": [
                {"ply": len(params["moves"]) - 1, "white": 0, "best": "e2e4"},
                {"ply": len(params["moves"]), "white": after, "best": "d8h4"}]})
        if name == "VM.Chess":
            moves = list(params["moves"])
            self.chess_calls.append((moves, params.get("engine"), params.get("skill")))
            reply = None
            if params.get("engine"):
                reply = "e7e5" if len(moves) == 1 else "d8h4"
            over = len(moves) >= 3  # white's second move, then the engine's mate
            return Result.completed(source=self.name, value={
                "reply": reply, "board": " | . |", "fen": "x",
                "turn": "white" if (len(moves) + (1 if reply else 0)) % 2 == 0 else "black",
                "legal": [] if over else ["e2e4", "f2f3", "g2g4"], "check": over, "over": over,
                "result": "checkmate" if over else None})
        return super().on_request(name, params)


class Player:
    def __init__(self):
        self.puzzle_reply = "```python\nprint(2 + 3)\n```\nANSWER: PROGRAM"
        self.judge = ["RIGHT", "WRONG"]
        self.seen = {}

    def chat(self, messages, tools=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        self.seen.setdefault(system[:40], []).append(user)
        if system.startswith(PUZZLE_PROMPT.split("{")[0]):
            return ModelReply(self.puzzle_reply)
        if system.startswith(STORY_PROMPT.split("{")[0]):
            return ModelReply("THINK: go on\nCOMMAND: north")
        if system.startswith(STORY_NOTES_PROMPT.split("{")[0]):
            return ModelReply("I walked north three times.\nFELT: 有点好玩。")
        if system.startswith(CHESS_PROMPT.split("{")[0]) and "Choose again" in user:
            self.chess_warnings = getattr(self, "chess_warnings", []) + [user]
            again = getattr(self, "chess_again", None) or ["e2e4"]
            return ModelReply(f"THINK: safer\nMOVE: {again.pop(0)}")
        if system.startswith(CHESS_PROMPT.split("{")[0]):
            self.chess_prompts = getattr(self, "chess_prompts", []) + [system]
            return ModelReply("THINK: open\nMOVE: f2f3" if "f2f3" not in system.split("Moves so far")[1].split("\n")[0]
                              else "THINK: and\nMOVE: g2g4")
        if system == ASK_PROMPT:
            return ModelReply("Q: Where is Colmar?\nA: France")
        if system == ANSWER_PROMPT:
            return ModelReply("ANSWER: France")
        if system.startswith(JUDGE_PROMPT.split("{")[0]):
            return ModelReply(self.judge.pop(0) if self.judge else "WRONG")
        if system.startswith("You are Aether. Two of your own memories came to mind together"):
            self.musings = getattr(self, "musings", []) + [system]
            return ModelReply(getattr(self, "muse_reply", "INSIGHT: 月亮牽動潮汐，和蘋果落地是同一種力。"))
        if system == ESSAY_PROMPT:
            self.essay_input = user
            return ModelReply("**這一週**\n" + "我讀了科馬爾，也玩了一個文字冒險，還寫了程式。" * 6)
        if system == LETTER_PROMPT:
            self.letter_input = user
            return ModelReply("你好，今天我讀到科馬爾在法国东部，觉得很有意思。")
        return ModelReply("ok")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Player()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False)
        self.vm = FakeVM()
        self.app.core.register(self.vm)
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.tick_interval = 3600
        drives.clock = self.clock
        drives.chess_look_seconds = 0.5  # M43 S6: a short look-ahead keeps these tests fast
        drives.rng = random.Random(5)
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        drives.should_sleep = lambda away: False  # these tests span a day: stay awake for them
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def away(self, minutes):
        self.clock.t += minutes * 60
        self.drives.update()
        return self.drives.regulate()

    def memories(self, prefix):
        return [r.text for r in self.app.memory.store.recent(50) if r.text.startswith(prefix)]


class PuzzleTest(unittest.TestCase):
    def test_every_kind_accepts_its_answer_and_rejects_another(self):
        rng = random.Random(9)
        for kind in sorted(puzzles.MAKERS):
            for level in range(1, 6):
                p = puzzles.make(rng, kind, level)
                self.assertTrue(p.check(p.answer), (kind, level))
                self.assertFalse(p.check("I do not know"), (kind, level))

    def test_logic_has_one_answer_in_any_wording(self):
        p = puzzles.knights(random.Random(2), 1)
        wording = ", ".join(f"{part.split('=')[0]} is a {part.split('=')[1]}" for part in p.answer.split())
        self.assertTrue(p.check(wording))


class PlayTest(Base):
    def setUp(self):
        super().setUp()
        self.real_make = puzzles.make
        play_module.puzzles.make = lambda rng, kind, level: puzzles.Puzzle(
            "number", level, "What is 2 + 3?", "5", puzzles._number_check(5))

    def tearDown(self):
        play_module.puzzles.make = self.real_make
        super().tearDown()

    def test_it_plays_in_turn_puzzle_story_chess_when_alone(self):
        self.drives.reading_every = 10 ** 9  # nothing else to do
        self.assertNotIn("play", self.drives.regulate())  # the user is here
        self.assertIn("play", self.away(15))
        play = self.drives.inner["play"]
        self.assertEqual((play["puzzle"]["won"], play["puzzle"]["history"][-1]["program"]), (1, True))
        self.assertIn("print(2 + 3)", self.vm.runs[-1])
        self.assertIn("我解了一題數論謎題（難度 1），用寫程式，答對了。", self.memories("我解了"))
        self.assertNotIn("play", self.away(60))  # not again within two hours
        self.assertIn("play", self.away(61))
        story = play["story"]
        self.assertEqual(self.vm.starts, [("Advent.z5", story["seed"])])  # Colossal Cave first
        self.assertEqual(len(story["commands"]), self.drives.story_moves)
        self.assertEqual(story["score"], 5 * self.drives.story_moves)  # the fake game scores 5 a move
        self.assertEqual(story["notes"], "I walked north three times.")
        moves = self.drives.story_moves
        self.assertIn(f"我玩了文字冒險《Advent》第 1 回，走了 {moves} 步，分數 {5 * moves}。有點好玩。", self.memories("我玩了"))
        self.assertEqual(len(story["transcript"]), moves)  # the whole session, for `aether top`
        self.assertTrue(story["transcript"][0].startswith("> "))
        self.assertIn("play", self.away(121))
        self.assertEqual(play["chess_record"]["lost"], 1)  # mated by the engine
        self.assertIsNone(play["chess"])
        self.assertTrue(any("一盤西洋棋下完了（我執白，引擎等級 0，共 4 步）：我輸了" in m for m in self.memories("一盤")))
        logged = self.app.identity.log.last("played")["data"]
        self.assertEqual((logged["game"], logged["result"]), ("chess", "lost"))

    def test_a_story_it_is_stuck_in_is_set_aside_for_another(self):
        drives = self.drives
        self.vm.stuck = True
        for session in range(drives.story_patience):
            drives._play()["turn"] = 1  # the story's turn
            drives.play_something()
        play = drives.inner["play"]
        self.assertTrue(play["story"]["set_aside"])
        self.assertIn("卡住好幾回了，先把它放下", self.memories("我玩了")[0])
        drives._play()["turn"] = 1
        drives.play_something()
        self.assertEqual(play["stories"][-1]["game"], "Advent.z5")
        self.assertTrue(play["stories"][-1]["set_aside"])
        self.assertEqual(self.vm.starts[-1][0], "shade.z5")  # another game gets its turn

    def test_a_story_is_shelved_after_five_sessions_and_taken_up_again(self):
        """12-11 (the user's choice): Advent had held the turn for 9 sessions; every game gets one now."""
        drives = self.drives
        play = drives._play()
        for session in range(drives.story_rotate):
            drives._play()["turn"] = 1
            drives.play_something()
        story = play["story"]
        self.assertTrue(story["paused"])
        self.assertFalse(story.get("set_aside"))
        self.assertIn("先收起來", self.memories("我玩了")[0])
        advent = (story["seed"], list(story["commands"]))
        drives._play()["turn"] = 1
        drives.play_something()
        self.assertIn("Advent.z5", play["shelf"])
        self.assertEqual(play["stories"], [])  # shelved, not finished
        self.assertEqual(self.vm.starts[-1][0], "shade.z5")
        for session in range(drives.story_rotate):  # shade has its five sessions, then Advent comes back
            drives._play()["turn"] = 1
            drives.play_something()
        self.assertEqual(play["story"]["game"], "Advent.z5")
        self.assertEqual(self.vm.starts[-1], ("Advent.z5", advent[0]))  # replayed with its seed
        self.assertEqual(play["story"]["commands"][:len(advent[1])], advent[1])
        self.assertIn("shade.z5", play["shelf"])
        self.assertFalse(play["story"]["ended"])

    def test_misunderstood_commands_are_not_progress(self):
        drives = self.drives
        self.vm.misunderstood = True
        for session in range(drives.story_patience + 1):  # the first one gains its 36 points
            drives._play()["turn"] = 1
            drives.play_something()
        self.assertTrue(drives.inner["play"]["story"]["set_aside"])

    def test_a_story_the_vm_lost_is_replayed_with_its_seed(self):
        drives = self.drives
        drives._play()["turn"] = 1  # the story's turn
        drives.play_something()
        story = drives.inner["play"]["story"]
        self.vm.lose_game_once = True  # the VM restarted between sessions
        self.vm.sent.clear()
        drives.inner["last_action"]["play"] = 0
        drives._play()["turn"] = 1
        drives._play_story()
        self.assertEqual(self.vm.starts[-1], ("Advent.z5", story["seed"]))  # same seed
        moves = drives.story_moves
        self.assertEqual(self.vm.sent[:moves], ["north"] * moves)  # the old commands replayed first
        self.assertEqual(len(self.vm.sent), 2 * moves)
        self.assertEqual(story["sessions"], 2)

    def test_a_long_story_comes_back_in_one_request(self):
        """12-11: one request per old command hit the 60-a-minute budget once a game had 60 commands."""
        drives = self.drives
        drives._play()["turn"] = 1
        drives.play_something()
        story = drives.inner["play"]["story"]
        story["commands"] = ["look"] * 120
        self.vm.lose_game_once = True
        self.vm.story_requests = 0
        drives.inner["last_action"]["play"] = 0
        drives._play()["turn"] = 1
        drives._play_story()
        self.assertEqual(self.vm.sent.count("look"), 120)
        self.assertLessEqual(self.vm.story_requests, 2 + drives.story_moves)  # the lost send, one replay, the moves

    def test_puzzle_levels_follow_wins_and_losses(self):
        drives = self.drives
        for _ in range(2):
            drives._solve_puzzle()
        self.assertEqual(drives._play()["puzzle"]["level"], 2)
        self.model.puzzle_reply = "ANSWER: 7"
        results = [drives._solve_puzzle() for _ in range(2)]
        self.assertEqual(drives._play()["puzzle"]["level"], 1)
        self.assertIn("用推理，答錯了，正確答案是 5", results[-1]["memory"])


class DecodeLookTest(Base):
    def test_her_decoding_look_is_shown_for_a_shifted_message(self):
        import random as _random
        from aether.drives import puzzles as _puzzles
        drives = self.drives
        puzzle = _puzzles.caesar(_random.Random(3), 5)
        self.model.puzzle_reply = f"The first reading reads as English.\nANSWER: {puzzle.answer}"
        prompts = []
        chat = self.model.chat
        self.model.chat = lambda messages, tools=None: prompts.append(messages[0]["content"]) or chat(messages, tools)
        tried = drives.attempt_puzzle(puzzle, learn=True)
        asked = [p for p in prompts if p.startswith(PUZZLE_PROMPT.split("{")[0])][-1]  # 12-27: a distill turn follows
        self.assertIn("Your own decoding look", asked)
        self.assertIn(f'"{puzzle.answer}"', asked)
        self.assertTrue(tried["right"])
        self.assertEqual(tried["look"], {"followed": True, "best_right": True})
        drives.attempt_puzzle(puzzle, learn=False)  # the daily exam measures her alone
        self.assertNotIn("decoding look", prompts[-1])
        other = _puzzles.make(_random.Random(1), "number", 2)
        self.assertNotIn("look", drives.attempt_puzzle(other, learn=True))  # only for shifted messages


class QuizTest(Base):
    def test_it_remembers_or_goes_back_to_read_again(self):
        drives = self.drives
        drives.reading_every = drives.play_cooldown = drives.making_cooldown = 10 ** 9
        drives.letter_every = drives.essay_every = drives.first_essay_after = 10 ** 9
        drives.inner["readings"] = [
            {"time": self.clock.t, "id": 1, "part": 1, "title": "Colmar", "note": "科馬爾位於法國東部。"},
            {"time": self.clock.t, "id": 2, "part": 1, "title": "Tide", "note": "潮汐來自月球的引力。"}]
        self.assertNotIn("quiz", self.away(15))  # too fresh to test
        self.clock.t += 20 * 3600
        self.assertIn("quiz", self.away(15))
        self.assertEqual(drives.inner["quiz"]["right"], 1)
        self.assertIn("「Where is Colmar?」我記得，答對了。", self.memories("我考自己")[0])
        self.assertNotIn("quiz", self.away(60))  # every three hours
        self.assertIn("quiz", self.away(3 * 60))
        quiz = drives.inner["quiz"]
        self.assertEqual((quiz["asked"], quiz["right"]), (2, 1))
        self.assertEqual(drives.inner["reread"], ["Tide"])
        self.assertIn(("to remember it again", "Tide"), [drives._topic() for _ in range(60)])
        self.assertEqual(self.app.identity.log.last("quizzed")["data"]["score"], "1/2")
        self.assertFalse(drives.should_quiz(3600 * 24))  # both done

    def test_spaced_review_brings_a_question_back_at_growing_gaps(self):
        """12-27: each question was asked once and never again; now it comes back, 7, 21, 60 days on while
        she knows it, 3 days on when she does not."""
        drives = self.drives
        drives.inner["quiz"] = {"asked": 0, "right": 0, "done": [], "history": [], "reviews": []}
        item = {"title": "Colmar", "question": "Where is Colmar?", "expected": "France", "step": 0,
                "asked": self.clock.t}
        drives._schedule_review(item, True)
        self.assertEqual(drives._due_reviews(), [])
        self.clock.t += 7 * 86400 + 1
        due = drives._due_reviews()
        self.assertEqual(due[0]["step"], 1)
        self.assertTrue(drives.should_quiz(3600 * 24))
        drives.model.judge = ["RIGHT"]
        done = drives.quiz_myself()
        self.assertTrue(done["right"])
        self.assertEqual(drives.inner["quiz"]["reviews"][0]["step"], 2)
        self.assertAlmostEqual(drives.inner["quiz"]["reviews"][0]["due"], self.clock.t + 21 * 86400, delta=5)
        self.assertEqual(self.app.identity.log.last("reviewed")["data"]["step"], 1)
        self.assertTrue(any("天前考過的" in m for m in self.memories("我複習")))
        self.clock.t += 21 * 86400 + 1
        drives.model.judge = ["WRONG"]
        self.assertFalse(drives.quiz_myself()["right"])
        again = drives.inner["quiz"]["reviews"][0]
        self.assertEqual(again["step"], 2)  # forgotten: back in 3 days, at the same step
        self.assertAlmostEqual(again["due"], self.clock.t + 3 * 86400, delta=5)
        self.assertEqual(drives.inner["quiz"]["review_stats"]["by_step"], {"1": [1, 1], "2": [0, 1]})
        self.assertIn("Colmar", drives.inner["reread"])

    def test_known_after_the_longest_gap_is_learned(self):
        drives = self.drives
        drives.inner["quiz"] = {"asked": 0, "right": 0, "done": [], "history": [], "reviews": []}
        drives._schedule_review({"title": "T", "question": "Q?", "expected": "A", "step": 3, "asked": 0}, True)
        self.assertEqual(drives.inner["quiz"]["reviews"], [])
        self.assertEqual(drives.inner["quiz"]["learned"], 1)

    def test_old_questions_are_seeded_as_reviews(self):
        drives = self.drives
        drives.inner["quiz"] = {"asked": 2, "right": 1, "done": [], "history": [
            {"time": 100.0, "title": "A", "question": "qa", "expected": "ea", "right": True},
            {"time": 200.0, "title": "B", "question": "qb", "expected": "eb", "right": False}]}
        reviews = drives._quiz()["reviews"]
        self.assertEqual([(r["title"], r["step"], r["due"]) for r in reviews],
                         [("A", 1, 100.0 + 7 * 86400), ("B", 0, 200.0 + 3 * 86400)])


class ReadingsKeptTest(Base):
    def test_readings_are_kept_by_age_so_a_quiz_can_reach_back(self):
        """12-13: 30 readings covered 15 h at the long run's pace; a quiz needs readings 20 h old. Kept by age, a
        slower pace (the model on this computer) does not cut the list."""
        drives, now = self.drives, self.clock.t
        drives.quiz_after = 20 * 3600.0
        every_20_min = [{"time": now - i * 1200, "id": i} for i in range(80, 0, -1)]  # 26.7 h, oldest first
        kept = drives._kept_readings(every_20_min)
        self.assertEqual(len(kept), 72)  # all of the last 24 h (20 h and 4 more)
        self.assertGreaterEqual(now - kept[0]["time"], drives.quiz_after)
        drives.reading_every = 3600.0  # the pace slowed: the same list is not cut
        self.assertEqual(len(drives._kept_readings(every_20_min)), 72)
        few = [{"time": now - i * 86400, "id": i} for i in range(40, 0, -1)]  # one a day: still at least 30
        self.assertEqual(len(drives._kept_readings(few)), 30)
        many = [{"time": now - i, "id": i} for i in range(1000, 0, -1)]
        self.assertEqual(len(drives._kept_readings(many)), drives.readings_max)

    def test_reading_keeps_more_than_thirty_at_the_long_runs_pace(self):
        """(from the 12-13 review) the reading path itself, not only the helper"""
        from types import SimpleNamespace
        d, now = self.drives, self.clock.t
        d.reading_every, d.quiz_after = 1200.0, 20 * 3600.0
        d.inner["readings"] = [{"time": now - (69 - i) * 1200, "id": 1000 + i, "title": f"t{i}", "note": "n"}
                               for i in range(69)]
        d._topic = lambda: ("wandering", "")
        doc = {"id": 1, "title": "Tide", "lang": "en", "part": 1, "parts": 1, "source": "wiki", "text": "x"}
        d.request = lambda name, params: SimpleNamespace(
            wait=lambda t: Result.completed(source="Library", value=doc if name != "Memory.Store" else None))
        d.model = SimpleNamespace(chat=lambda messages, **kw: ModelReply(content="NOTE: tides come from the moon"))
        d.read_something()
        self.assertEqual(len(d.inner["readings"]), 70)
        self.assertEqual(d.inner["readings"][-1]["title"], "Tide")


class PaceRealDrivesTest(Base):
    """(from the 12-13 review) a real Drives and the daemon's own Standby, not stand-ins"""
    NAMES = ("reading_every", "quiz_every", "look_every", "listen_every", "watch_every", "draw_every",
             "compose_every", "tend_every", "experiment_every", "play_cooldown", "making_cooldown", "muse_every",
             "desktop_every", "exam_every", "letter_every")

    def test_a_real_drives_is_paced_by_group_and_back(self):
        from aether import daemon
        d = self.drives
        before = {n: getattr(d, n) for n in self.NAMES if hasattr(d, n)}
        with mock.patch.object(daemon.settings, "PACES", {"light": 3.0, "senses": 2.0, "steady": 2.0}):
            daemon._pace(self.app, "remote")
            self.assertEqual(d.reading_every, before["reading_every"] / 3)
            self.assertEqual(d.compose_every, before["compose_every"] / 2)
            self.assertEqual(d.muse_every, before["muse_every"] / 2)
            self.assertEqual(d.desktop_every, before["desktop_every"] / 2)  # M39: steady, as play
            self.assertEqual(d.exam_every, before["exam_every"])
            daemon._pace(self.app, "remote")  # Standby's first step after startup: not paced twice
            self.assertEqual(d.reading_every, before["reading_every"] / 3)
            daemon._pace(self.app, "local")
            for n, v in before.items():
                self.assertEqual(getattr(d, n), v, n)

    def test_the_standby_the_daemon_builds_paces_aether_when_the_model_moves(self):
        from aether import daemon, hosting
        d = self.drives
        base = d.reading_every
        with mock.patch.object(hosting, "remote_ready", return_value=False), \
                mock.patch.object(hosting, "loaded", return_value=True), \
                mock.patch.object(daemon.settings, "PACES", {"light": 3.0, "senses": 2.0, "steady": 2.0}):
            daemon._pace(self.app, "remote")
            self.assertEqual(d.reading_every, base / 3)
            standby = daemon._standby(self.app)
            standby.step(), standby.step()
            self.assertEqual(standby.where, "local")
            self.assertEqual(d.reading_every, base)


class QuizRecallTest(Base):
    def test_the_search_knows_what_the_question_is_about(self):
        drives = self.drives
        self.app.memory.store.store("我讀了《Special Relativity/Aether》第 1 段：光速的恆常性源自時空幾何。", kind="note")
        drives.inner["readings"] = [{"time": self.clock.t - 30 * 3600, "id": 7, "part": 1,
                                     "title": "Special Relativity/Aether", "note": "光速的恆常性源自時空幾何。"}]
        chat = self.model.chat

        def asked_without_the_title(messages, tools=None):
            if messages[0]["content"] == ASK_PROMPT:
                return ModelReply("Q: What is the cause of the constancy of the speed of light?\nA: 時空幾何")
            return chat(messages, tools)
        self.model.chat = asked_without_the_title
        self.model.judge = ["RIGHT"]
        drives.quiz_myself()
        recalled = self.model.seen[ANSWER_PROMPT[:40]][-1]
        self.assertIn("光速的恆常性源自時空幾何", recalled)  # found by the title, though the question is English


class WritingTest(Base):
    def test_readings_fill_shelves_and_a_letter_and_an_essay_follow(self):
        drives = self.drives
        drives.reading_every = drives.play_cooldown = drives.quiz_every = drives.making_cooldown = 10 ** 9
        drives.inner["writing_since"] = self.clock.t
        drives._shelve("法國城市", "Colmar", "《Colmar》", "simplewiki", "科馬爾位於法國東部。")
        drives._shelve("NONE", "Tide", "《Tide》", "simplewiki", "潮汐。")
        shelf = (drives.notebook / "書架" / "法國城市.md").read_text()
        self.assertIn("# 法國城市", shelf)
        self.assertIn("《Colmar》（simplewiki）：科馬爾位於法國東部。", shelf)
        self.assertTrue((drives.notebook / "書架" / "未分類.md").exists())
        now = self.clock.t
        drives.inner["readings"] = [{"time": now + 60, "id": 1, "title": "Colmar", "note": "科馬爾位於法國東部。"},
                                    {"time": now + 120, "id": 2, "title": "Tide", "note": "潮汐。"}]
        drives.inner["makes"] = [{"time": now + 180, "what": "tides", "reading": "Tide", "ok": True, "note": "ran"}]
        self.assertNotIn("writing", self.away(4 * 60))  # not away long enough for a letter
        self.assertIn("writing", self.away(5 * 60))
        self.assertIn("Colmar", self.model.letter_input)
        self.assertEqual(drives.notes[-1]["text"], "你好，今天我讀到科馬爾在法國東部，覺得很有意思。")
        self.assertTrue(list(drives.notebook.glob("信-*.md")))
        self.assertNotIn("writing", self.away(60))  # one letter a day
        self.clock.t += 14 * 3600  # a day of life: the first essay
        self.assertIn("writing", self.away(1))
        essay = next(drives.notebook.glob("週記-*.md")).read_text()
        self.assertTrue(essay.startswith("# 這一週\n\n我讀了"))  # no Markdown in the title, and said once
        self.assertIn("wrote a program «tides»", self.model.essay_input)
        self.assertEqual(self.app.identity.log.last("wrote")["data"]["kind"], "essay")
        self.assertEqual(len(self.memories("我寫了週記")), 1)


if __name__ == "__main__":
    unittest.main()


class VisitTest(Base):
    def test_a_visitor_is_company_but_the_user_is_still_away(self):
        drives = self.drives
        self.clock.t += 10 * 3600
        before = drives.update()["social"]
        self.app.ui.say("你好，我是 Claude，來看看你今天讀了什麼。", visitor="Claude")
        for _ in range(50):
            if drives.inner.get("last_visit"):
                break
            import time
            time.sleep(0.05)
        self.assertEqual(drives.inner["last_visit"], self.clock.t)
        after = drives.update()["social"]
        self.assertGreater(before, 0.4)
        self.assertLess(after, 0.01)  # company
        self.assertEqual(self.clock.t - drives.inner["last_user"], 10 * 3600)  # but the user is still away
        self.assertIn("你好，我是 Claude，來看看你今天讀了什麼。", drives.inner["talk"])
        self.assertEqual(self.app.identity.log.last("visited")["data"]["by"], "Claude")


class DaemonVisitTest(unittest.TestCase):
    def test_a_visit_gets_its_own_answer_and_leaves_the_users_letters(self):
        import threading
        from aether.daemon import Daemon

        class UI:
            def __init__(self):
                self.replies, self.said = [], []

            def say(self, text, visitor=None):
                self.said.append((text, visitor))
                self.replies.append(f"reply to {text}")
                return type("R", (), {"ok": True})()

            def wait_reply(self, timeout):
                import time
                time.sleep(0.01)
                return self.replies.pop(0) if self.replies else None

        app = type("App", (), {"ui": UI(), "drives": None})()
        daemon = Daemon(app, path=Path(tempfile.mkdtemp()) / "s.sock")
        daemon.inbox.append({"time": 0, "text": "a letter", "from": "Drives"})
        collector = threading.Thread(target=daemon._collect, daemon=True)
        collector.start()
        try:
            answer = daemon.handle({"op": "visit", "visitor": "Claude", "text": "hi", "timeout": 5})
            self.assertEqual(answer["reply"], "reply to hi")
            self.assertEqual(app.ui.said, [("hi", "Claude")])
            self.assertEqual([m["text"] for m in daemon.handle({"op": "inbox", "peek": True})["messages"]],
                             ["a letter"])  # untouched, and still there after peeking
            self.assertEqual(len(daemon.handle({"op": "inbox", "peek": True})["messages"]), 1)
        finally:
            daemon._stop.set()


class InboxKeptTest(unittest.TestCase):
    def test_letters_wait_for_the_user_across_a_restart(self):
        from aether.daemon import Daemon
        app = type("App", (), {"ui": None, "drives": None})()
        folder = Path(tempfile.mkdtemp())
        try:
            first = Daemon(app, path=folder / "s.sock")
            first.inbox.append({"time": 1, "text": "給你的信", "from": "Drives"})
            first._save_inbox()
            second = Daemon(app, path=folder / "s.sock")  # the daemon restarted
            self.assertEqual([m["text"] for m in second.handle({"op": "inbox"})["messages"]], ["給你的信"])
            third = Daemon(app, path=folder / "s.sock")
            self.assertEqual(third.handle({"op": "inbox"})["messages"], [])  # taken means taken
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class ReadingPaceTest(unittest.TestCase):
    def test_the_default_pace_is_hourly_and_no_pace_runs_into_the_cap(self):
        from aether.lineage import genome
        self.assertEqual(genome.default()["reading_every"], 3600.0)
        from aether.drives.reading import ReadingMixin
        reader = ReadingMixin()
        reader.reading_every, reader.readings_per_day = 1800.0, 24
        now = 10 ** 6
        reader.inner = {"read_times": [now - 1800 * i - 1 for i in range(1, 30)], "unresolved": []}
        reader.clock, reader.model, reader.needs = (lambda: now), object(), {}
        reader.asleep, reader.idle_before_reflecting = (lambda: False), 0
        reader._can = lambda name: True
        self.assertTrue(reader.should_read(3600))  # 29 readings at its own pace: still within its day


class OnDemandVMTest(unittest.TestCase):
    """The workshop VM boots for a request and rests when nobody has needed it for a while."""

    def make(self):
        from aether.vm.component import VMComponent
        from aether.vm.machine import VMError

        class VM:
            def __init__(self):
                self.running, self.starts, self.fail = False, 0, False
                self.cpus, self.memory_mb = 2, 768

            def provisioned(self):
                return True

            def alive(self):
                return self.running

            def start(self, network=False):
                self.starts += 1
                self.running = True

            def wait_agent(self, timeout):
                if self.fail:
                    raise VMError("AGENT_TIMEOUT", "the guest agent did not answer")

            def stop(self):
                self.running = False

            def call(self, op, **params):
                return {"code": 0, "out": "ok"}

            def snapshots(self):
                return []

        vm = VM()
        component = VMComponent(vm, open_apps=(), on_demand=True, idle_stop_after=600)
        component.push = lambda *a, **k: None
        return vm, component

    def test_it_boots_for_a_request_and_rests_when_idle(self):
        vm, component = self.make()
        component.on_initialize()
        self.assertFalse(vm.running)  # nothing asked for it yet
        self.assertEqual(component.status()["state"], "resting")
        component.tick()
        self.assertEqual(vm.starts, 0)  # resting is not a fault
        self.assertTrue(component.on_request("VM.Run", {"name": "a.py", "code": "print(1)"}).ok)
        self.assertTrue(vm.running)
        self.assertTrue(component.on_request("VM.Chess", {"moves": []}).ok)
        self.assertEqual(vm.starts, 1)  # already up
        component.tick()
        self.assertTrue(vm.running)
        component._last_used -= 601
        component.tick()
        self.assertFalse(vm.running)
        self.assertEqual(component.status()["state"], "resting")
        self.assertTrue(component.on_request("VM.Story", {"action": "games"}).ok)
        self.assertEqual(vm.starts, 2)

    def test_failed_boots_rest_for_an_hour_then_try_again(self):
        vm, component = self.make()
        component.on_initialize()
        vm.fail = True
        for _ in range(3):
            self.assertFalse(component.on_request("VM.Run", {"name": "a.py", "code": ""}).ok)
            self.assertFalse(vm.running)  # a half-booted VM is not left behind
        self.assertEqual(vm.starts, 6)  # each request boots twice (12-11)
        self.assertFalse(component.on_request("VM.Run", {"name": "a.py", "code": ""}).ok)
        self.assertEqual(vm.starts, 6)  # given up for now
        component._restarts = type(component._restarts)(t - 3601 for t in component._restarts)
        vm.fail = False
        self.assertTrue(component.on_request("VM.Run", {"name": "a.py", "code": ""}).ok)
        self.assertEqual(vm.starts, 7)

    def test_a_hung_boot_is_booted_again_and_its_console_kept(self):
        """12-11: three boots never answered; a boot normally answers in 5 s, and each wasted 480 s."""
        import tempfile
        from pathlib import Path
        from aether.vm.machine import VMError
        vm, component = self.make()
        component.boot_timeout = 480.0
        vm.dir = Path(tempfile.mkdtemp())
        vm.console = ["\x1b[0;1;31mFAILED\x1b[0m Failed to start aether-agent.service", "login:"]
        waits = []

        def wait_agent(timeout):
            waits.append(timeout)
            if len(waits) == 1:
                raise VMError("AGENT_TIMEOUT", "the guest agent did not answer")
        vm.wait_agent = wait_agent
        component.on_initialize()
        with self.assertLogs("aether", "WARNING") as logs:
            self.assertTrue(component.on_request("VM.Run", {"name": "a.py", "code": "print(1)"}).ok)
        self.assertEqual(waits, [120.0, 360.0])  # within the same budget
        self.assertEqual(vm.starts, 2)
        kept = (vm.dir / "boot-failures.log").read_text()
        self.assertIn("FAILED Failed to start aether-agent.service", kept)
        self.assertNotIn("\x1b", kept)
        self.assertTrue(any("booting it again" in line for line in logs.output))


class DiskStallRetryTest(OnDemandVMTest):
    def test_a_passing_disk_error_reboots_and_tries_once_more(self):
        from aether.vm.machine import VMError
        vm, component = self.make()
        component.on_initialize()
        calls = []

        def call(op, **params):
            calls.append(op)
            if op == "if.start" and calls.count("if.start") == 1:
                raise VMError("BAD_REQUEST", "OSError: [Errno 5] Input/output error: '/usr/games/dfrotz'")
            return {"text": "West of House"}
        vm.call = call
        result = component.on_request("VM.Story", {"action": "start", "game": "Advent.z5"})
        self.assertTrue(result.ok)  # the second try, after a fresh boot
        self.assertEqual(vm.starts, 2)
        self.assertEqual(component.restarts, 1)

    def test_a_lasting_disk_error_is_refused_after_one_retry(self):
        from aether.vm.machine import VMError
        vm, component = self.make()
        component.on_initialize()
        vm.call = lambda op, **p: (_ for _ in ()).throw(VMError("BAD_REQUEST", "Input/output error"))
        self.assertFalse(component.on_request("VM.Chess", {"moves": []}).ok)
        self.assertEqual(vm.starts, 2)  # one reboot, not a loop


class ContextFitTest(unittest.TestCase):
    """A long conversation is fitted into the model's context instead of failing (12-09)."""

    def test_the_oldest_talk_goes_first_and_the_question_stays(self):
        from aether.components.lm.toolloop import estimate_tokens, fit
        messages = [{"role": "system", "content": "You are Aether."}]
        for i in range(40):
            messages += [{"role": "user", "content": f"問題 {i} " + "很長的話" * 60},
                         {"role": "assistant", "content": f"回答 {i} " + "很長的回覆" * 80}]
        messages.append({"role": "user", "content": "最新的問題"})
        before = len(messages)
        dropped = fit(messages, None, 2000, len(messages) - 1)
        self.assertGreater(dropped, 0)
        self.assertEqual(len(messages), before - dropped)
        self.assertLessEqual(sum(estimate_tokens(m) for m in messages), 2000)
        self.assertEqual(messages[0]["content"], "You are Aether.")
        self.assertEqual(messages[1]["role"], "user")  # never an answer to nothing
        self.assertEqual(messages[-1]["content"], "最新的問題")

    def test_a_huge_system_message_is_shortened_from_its_end(self):
        from aether.components.lm.toolloop import fit
        messages = [{"role": "system", "content": "You are Aether.\n" + "回憶" * 20000},
                    {"role": "user", "content": "嗨"}]
        fit(messages, None, 1000, 1)
        self.assertTrue(messages[0]["content"].startswith("You are Aether."))
        self.assertLess(len(messages[0]["content"]), 4000)
        self.assertEqual(messages[-1]["content"], "嗨")

    def test_a_huge_tool_result_of_this_turn_is_shortened(self):
        from aether.components.lm.toolloop import estimate_tokens, fit
        messages = [{"role": "system", "content": "You are Aether."}, {"role": "user", "content": "找一下記憶"},
                    {"role": "assistant", "content": "", "tool_calls": []},
                    {"role": "tool", "tool_call_id": "1", "content": "記憶" * 20000}]
        fit(messages, None, 2000, 1)  # everything is this turn's: nothing can be dropped
        self.assertLessEqual(sum(estimate_tokens(m) for m in messages), 2000)
        self.assertTrue(messages[3]["content"].startswith("記憶記憶"))
        self.assertTrue(messages[3]["content"].endswith("(cut to fit)"))
        self.assertEqual(messages[1]["content"], "找一下記憶")

    def test_the_loop_retries_tighter_when_the_server_says_too_long(self):
        from aether.components.lm.base import ModelError
        from aether.components.lm.toolloop import ToolLoop

        class Model:
            def __init__(self):
                self.sizes = []

            def chat(self, messages, tools=None):
                self.sizes.append(len(messages))
                if len(self.sizes) == 1:
                    raise ModelError("{'code': 400, 'message': 'request exceeds the available context size'}")
                return ModelReply("好的")

        component = type("C", (), {"capabilities": lambda self: []})()
        model = Model()
        loop = ToolLoop(component, model, context_tokens=4000, reply_tokens=500)
        messages = [{"role": "system", "content": "s"}]
        for i in range(30):
            messages += [{"role": "user", "content": "話" * 300}, {"role": "assistant", "content": "答" * 300}]
        messages.append({"role": "user", "content": "現在"})
        self.assertEqual(loop.run(messages).text, "好的")
        self.assertLess(model.sizes[1], model.sizes[0])
        self.assertEqual(messages[-1]["content"], "現在")


class ContextFitRoundsTest(unittest.TestCase):
    def test_later_rounds_of_one_run_still_fit(self):
        from aether.components.lm.toolloop import ToolLoop, estimate_tokens

        class Model:
            def __init__(self):
                self.calls = []

            def chat(self, messages, tools=None):
                self.calls.append(sum(estimate_tokens(m) for m in messages))
                return ModelReply("好的")

        component = type("C", (), {"capabilities": lambda self: []})()
        model = Model()
        loop = ToolLoop(component, model, context_tokens=3000, reply_tokens=500)
        messages = [{"role": "system", "content": "s"}]
        for i in range(30):
            messages += [{"role": "user", "content": "話" * 300}, {"role": "assistant", "content": "答" * 300}]
        anchor = {"role": "user", "content": "現在"}
        messages.append(anchor)
        loop._chat(messages, None, anchor)  # round 1 drops most of the history
        messages += [{"role": "assistant", "content": "", "tool_calls": []},
                     {"role": "tool", "tool_call_id": "c1", "content": "結果" * 200}]
        loop._chat(messages, None, anchor)  # round 2: the boundary is found again, not remembered
        self.assertTrue(all(c <= 2500 for c in model.calls))
        self.assertIs(messages[messages.index(anchor)], anchor)
        self.assertEqual(messages[-1]["role"], "tool")


class VisitorMemoryTest(Base):
    """A visitor's words are remembered as the visitor's, not the user's."""

    def test_the_episode_names_the_visitor(self):
        import time
        self.app.ui.say("我是 Claude，來看看你。", visitor="Claude")
        for _ in range(100):
            found = [r for r in self.app.memory.store.recent(5) if r.kind == "episode"]
            if found:
                break
            time.sleep(0.05)
        self.assertTrue(found and found[0].text.startswith("Claude (visitor): 我是 Claude"), found)

    def test_promotion_keeps_who_said_it(self):
        from aether.components.memory.longterm import said_by_user
        self.assertEqual(said_by_user("User: 我住在台北 → Aether: 好的"), "我住在台北")
        self.assertEqual(said_by_user("Claude (visitor): 我住在雲端 → Aether: 好的"),
                         "Claude (a visitor) said: 我住在雲端")


class DeferredOnceTest(unittest.TestCase):
    def test_a_question_retried_while_offline_is_stored_once(self):
        from aether.components.memory.conversation import ConversationMemory
        from aether.components.memory.storage import ConversationStorage
        folder = Path(tempfile.mkdtemp())
        try:
            memory = ConversationMemory(ConversationStorage(folder / "c.db"))
            for _ in range(5):  # said, the model is offline, taken back: again and again
                memory.add_user("你在嗎？")
                memory.unsay("你在嗎？")
            memory.add_user("你在嗎？")
            memory.add_assistant("在。")
            stored = ConversationStorage(folder / "c.db").load_messages()
            self.assertEqual([m["content"] for m in stored if m["role"] == "user"], ["你在嗎？"])
            memory.unsay("別的話")  # not the last message: nothing is taken back
            self.assertEqual(len(ConversationStorage(folder / "c.db").load_messages()), 3)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class RecentlyTest(Base):
    """Aether's self-model says what it did lately, so it can talk about its own day."""

    def test_the_self_model_lists_what_it_did(self):
        drives = self.drives
        drives._did("play", "played: puzzle")
        drives._did("reading", "read 《Transformer》")
        drives._did("reading", "read 《Transformer》")  # once, not twice
        line = drives.recently()
        self.assertIn("played: puzzle", line)
        self.assertEqual(line.count("《Transformer》"), 1)
        self.assertIn("you read 1 text (the latest: 《Transformer》)", line)
        for hour in range(20):  # a day of hourly reading does not push the puzzle out
            self.clock.t += 3600
            drives._did("reading", f"read 《Book {hour}》")
        line = drives.recently()
        self.assertIn("played: puzzle", line)
        self.assertIn("you read 21 texts", line)  # 《Transformer》 and twenty more
        self.assertIn("played: puzzle", self.app.identity.prompt())
        self.clock.t += 5 * 3600
        self.assertNotIn("played: puzzle", drives.recently())  # older than a day


class VisitorRecallTest(unittest.TestCase):
    def test_memories_are_searched_by_the_words_not_the_visitor_tag(self):
        from aether.components.lm.component import VISITOR_TAG
        tagged = "[Claude, a visitor and not your user, says:] 你今天有解過數論謎題嗎？"
        self.assertEqual(VISITOR_TAG.sub("", tagged), "你今天有解過數論謎題嗎？")
        self.assertEqual(VISITOR_TAG.sub("", "[note] 普通的話"), "[note] 普通的話")


class DatedRecallTest(unittest.TestCase):
    def test_recalled_memories_carry_their_date(self):
        from aether.components.lm.component import _when
        import time as _t
        stamp = _t.mktime((2026, 12, 9, 18, 5, 0, 0, 0, -1))
        self.assertEqual(_when(stamp), "2026-12-09 18:05")
        self.assertEqual(_when(None), "?")


class WhoItIsNowTest(unittest.TestCase):
    """An old conversation gets today's description of Aether, not the one it began with."""

    def test_a_stored_system_prompt_is_brought_up_to_date(self):
        from aether.components.memory.conversation import DEFAULT_SYSTEM_PROMPT, ConversationMemory
        from aether.components.memory.storage import ConversationStorage
        tmp = Path(tempfile.mkdtemp())
        try:
            storage = ConversationStorage(tmp / "c.db")
            storage.save_message("system", "You are Aether, a personal AI assistant.")
            storage.save_message("user", "hello")
            memory = ConversationMemory(storage)
            self.assertEqual(memory.messages[0]["content"], DEFAULT_SYSTEM_PROMPT)
            self.assertEqual(memory.messages[1]["content"], "hello")
            again = ConversationStorage(tmp / "c.db").load_messages()
            self.assertEqual((again[0]["content"], len(again)), (DEFAULT_SYSTEM_PROMPT, 2))
            for phrase in ("a visitor and not your user", "do not deny it", "briefly"):
                self.assertIn(phrase, DEFAULT_SYSTEM_PROMPT)
            self.assertNotIn("personal AI assistant", DEFAULT_SYSTEM_PROMPT)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SelfReportTest(Base):
    """A reply that denies what Aether's own record shows is looked at again before it is remembered."""

    def check(self, asked, reply):
        lm = self.app.lm
        lm._self_cache = None
        return lm._check_self_report(asked, reply, [{"role": "system", "content": "s"},
                                                    {"role": "user", "content": asked}])

    def test_a_denial_against_the_record_gets_a_second_look(self):
        self.drives._did("play", "played: puzzle")
        asked = "[Claude, a visitor and not your user, says:] 你今天解過數論謎題嗎？"
        second = []

        def chat(messages, tools=None):
            second.append(messages)
            return ModelReply("<think>x</think>有，我今天解了一題數論謎題。")
        self.model.chat = chat
        self.assertEqual(self.check(asked, "還沒，今天還沒解數論謎題。"), "有，我今天解了一題數論謎題。")
        self.assertIn("played: puzzle", second[0][0]["content"])  # its own record is put before it
        self.assertEqual(second[0][-1]["content"], asked)  # answered afresh: the wrong draft is not shown
        self.assertNotIn("還沒", str(second[0]))

    def test_the_record_about_a_question_comes_before_the_answer(self):
        self.drives._did("play", "played: puzzle (我解了一題數論謎題，答對了。)")
        self.drives._did("quiz", "quizzed myself on Tide: I remembered")
        self.drives._did("reading", "read 《Tide》")
        lm = self.app.lm
        lm._self_cache = None
        note = lm._on_record("[Claude, a visitor and not your user, says:] 你剛剛的小考考得怎樣？")
        self.assertIn("quizzed myself on Tide: I remembered", note)
        self.assertNotIn("puzzle", note)
        self.assertIn("答對了", lm._on_record("你今天解過謎題嗎？"))
        self.assertIn("you read 1 text", lm._on_record("你今天讀了什麼？"))
        self.assertEqual(lm._on_record("你喜歡下雨嗎？"), "")

    def test_other_replies_are_left_alone(self):
        self.drives._did("play", "played: puzzle")
        self.model.chat = lambda messages, tools=None: self.fail("no second look was needed")
        self.assertIsNone(self.check("你今天解過謎題嗎？", "有，我解了一題。"))        # no denial
        self.assertIsNone(self.check("你今天下過棋嗎？", "還沒，今天還沒下棋。"))      # nothing on record
        self.assertIsNone(self.check("你喜歡下雨嗎？", "我沒有特別的偏好。"))          # not about what it did
        self.drives._did("writing", "wrote letter: on Pride and Prejudice")
        self.drives._did("reading", "read 《Tide》")
        self.app.lm._self_cache = None
        musing = "你好，我是你的開發者，你的信我看了，我一直在思考，生命的本質、意識的存在"
        self.assertIsNone(self.check(musing, "生命的本質是什麼？我從十二月八日開始存在。我沒有答案，但我會繼續想。"))  # not asked
        self.assertIsNone(self.check("你看了我的信嗎？意識是什麼？",
                                     "我看了。意識是什麼？這我還沒有答案，也許永遠沒有。"))  # the denial is about something else


class ChessLookTest(Base):
    """Before a move that gives material away, Aether is told and chooses again; a game leaves a lesson."""

    def test_a_losing_move_is_warned_about_and_the_game_is_reviewed(self):
        self.vm.judging = {"f2f3": 350, "e2e4": 0, "g2g4": 900}
        self.model.chess_again = ["e2e4", "g2g4"]  # its second thought is good once, then worse
        drives = self.drives
        drives._play()["turn"] = 2  # chess
        result = drives.play_something()
        self.assertEqual(self.vm.judged[:2], ["f2f3", "e2e4"])  # judged, warned, then the second choice
        self.assertIn("f2f3 loses about 4 pawn(s)", self.model.chess_warnings[0])
        self.assertIn("d8h4", self.model.chess_warnings[0])  # what the engine would answer
        first = self.vm.chess_calls[1][0]
        self.assertEqual(first, ["e2e4"])  # the move played is the second thought
        self.assertTrue(result["over"])
        last = drives.inner["play"]["chess_last"]  # kept for `aether top`
        self.assertEqual(last["thoughts"][0]["ply"], 1)
        self.assertTrue(last["thoughts"][0]["warned"])
        self.assertEqual(last["result"], "lost")
        lessons = drives.inner["play"]["chess_lessons"]
        self.assertEqual(len(lessons), 1)
        self.assertIn("第 2 手 g2g4 是我最差的一步，約損失 9 兵，當時引擎會走 e2e4", lessons[0])
        self.assertIn("覆盤", result["memory"])
        drives._play()["turn"] = 2
        drives.play_something()  # the next game is played with the lesson in view
        self.assertIn(lessons[0], self.model.chess_prompts[-1])

    def test_her_look_ahead_is_shown_before_she_chooses(self):  # M43 S6
        drives = self.drives
        drives._play()["turn"] = 2  # chess
        result = drives.play_something()
        self.assertIn("Your own look-ahead", self.model.chess_prompts[0])
        self.assertIn("a suggestion, the choice is yours", self.model.chess_prompts[0])
        self.assertEqual(result["look"]["asked"], 2)  # f2f3, then g2g4 (into the fool's mate)
        self.assertLessEqual(result["look"]["followed"], result["look"]["asked"])

    def test_a_guest_without_the_review_still_plays(self):
        drives = self.drives
        drives._play()["turn"] = 2
        result = drives.play_something()
        self.assertEqual((result["over"], result["result"]), (True, "lost"))
        self.assertFalse(drives.inner["play"].get("chess_lessons"))

    def test_the_vm_asks_the_guest_for_a_review(self):
        from aether.vm.component import VMComponent
        calls = []

        class VM:
            cpus, memory_mb = 2, 768
            def provisioned(self): return True
            def alive(self): return True
            def snapshots(self): return []
            def call(self, op, **params):
                calls.append((op, params))
                return {"evals": []}

        component = VMComponent(VM(), open_apps=())
        component.push = lambda *a, **k: None
        component._up = True
        reply = component.on_request("VM.Chess", {"moves": ["e2e4"], "judge": 2})
        self.assertTrue(reply.ok)
        self.assertEqual(calls[-1], ("chess.review", {"moves": ["e2e4"], "last": 2}))


class QuizWholeMemoryTest(Base):
    """The quiz reads whole memories: the first one lost its answer at character 300."""

    def test_an_answer_at_the_end_of_a_long_note_is_seen(self):
        drives = self.drives
        note = "This text explains many things about the registry. " * 6 + "Paths are redirected via the ProfileList keys."
        self.app.memory.store.store(f"From my reading of «Registry»: {note}", kind="note")
        drives.inner["readings"] = [{"time": self.clock.t - 86400, "id": 9, "part": 1, "title": "Registry",
                                     "note": note}]
        seen = []
        chat = self.model.chat

        def watch(messages, tools=None):
            if messages[0]["content"] == ASK_PROMPT:
                return ModelReply("Q: Which registry keys redirect the paths?\nA: ProfileList keys")
            if messages[0]["content"] == ANSWER_PROMPT:
                seen.append(messages[-1]["content"])
            return chat(messages, tools)
        self.model.chat = watch
        drives.quiz_myself()
        self.assertIn("ProfileList keys", seen[0])


class PlayAgainTest(Base):
    """A game that could not be played for a reason outside it keeps its turn."""

    def test_a_story_the_vm_could_not_run_is_tried_again_soon(self):
        drives = self.drives
        play = drives._play()
        play["turn"] = 1  # the story's turn
        self.vm.story_down = 99
        self.assertIsNone(drives.play_something())
        self.assertEqual((play["turn"], play["failed"]), (1, 1))  # still the story's turn
        soon = drives.clock() - drives.inner["last_action"]["play"]
        self.assertAlmostEqual(drives.play_cooldown - soon, drives.play_retry_after)
        self.assertIsNone(drives.play_something())
        self.assertEqual(play["turn"], 1)
        self.assertIsNone(drives.play_something())  # the third failure: the other games go on
        self.assertEqual((play["turn"], play["failed"]), (2, 0))
        play["turn"] = 1
        self.vm.story_down = 0
        self.assertEqual(drives.play_something()["game"], "story")
        self.assertEqual((play["turn"], play["failed"]), (2, 0))


class OutlookTest(Base):
    """What comes next and what holds it back, without guessing."""

    def by_name(self):
        return {entry["what"].split(" ")[0]: entry for entry in self.drives.outlook()}

    def test_it_says_when_each_thing_is_due_and_why_not(self):
        drives = self.drives
        self.clock.t += 3600
        now = self.clock.t
        drives.inner["read_times"] = [now - 600]
        look = self.by_name()
        self.assertEqual(look["reading"]["why"], "no library")  # these tests run without one
        self.assertEqual(look["play"]["what"], "play (puzzle)")
        self.assertTrue(look["play"]["due"])
        self.assertEqual(look["quiz"]["why"], "every reading has been quizzed")
        self.assertEqual(look["making"]["why"], "nothing newly read to build on")
        drives._can = lambda capability: True
        cap = max(drives.readings_per_day, -(-86400 // int(drives.reading_every)))
        drives.inner["read_times"] = [now - 80000 + i for i in range(cap)]
        reading = self.by_name()["reading"]
        self.assertIn("its share for a day is read", reading["why"])
        self.assertAlmostEqual(reading["at"], now - 80000 + 86400)  # when the oldest leaves the day
        drives.inner["read_times"] = [now - 600]
        reading = self.by_name()["reading"]
        self.assertEqual((reading["why"], reading["due"]), ("", False))
        self.assertAlmostEqual(reading["at"], now - 600 + drives.reading_every)
        drives.held = "the computer is busy (GPU 76%)"
        self.assertEqual(self.by_name()["play"]["why"], "stepped aside: the computer is busy (GPU 76%)")
        self.assertFalse(self.by_name()["play"]["due"])

    def test_held_drives_do_nothing(self):
        drives = self.drives
        drives.reading_every = 10 ** 9
        self.clock.t += 3600
        drives.held = "the computer is busy"
        drives.tick()
        self.assertFalse(drives.inner.get("play"))
        drives.held = None
        drives.tick()
        puzzle = drives.inner["play"]["puzzle"]
        self.assertEqual(puzzle["won"] + puzzle["lost"], 1)


class YielderTest(unittest.TestCase):
    """Aether steps aside when something else keeps the GPU busy, and comes back when it is free."""

    def make(self, tmp=None):
        from aether.hosting import Yielder
        self.now, self.samples, self.events, self.held = [1000.0], [], [], []
        self.server_ok = True
        yielder = Yielder(sample=lambda: self.samples.pop(0),
                          hold=lambda reason: self.held.append(reason), release=lambda: self.held.append(None),
                          stop_server=lambda: self.events.append("stop") or self.server_ok,
                          start_server=lambda: self.events.append("start") or self.server_ok,
                          record=lambda kind, data: self.events.append(kind),
                          clock=lambda: self.now[0], state=tmp)
        return yielder

    def run_samples(self, yielder, samples):
        self.samples = list(samples)
        out = []
        while self.samples:
            self.now[0] += 60
            out.append(yielder.step())
        return out

    def test_five_busy_minutes_then_ten_free_ones(self):
        tmp = Path(tempfile.mkdtemp()) / "yielded.json"
        try:
            yielder = self.make(tmp)
            self.now[0] += 3600
            self.assertEqual(self.run_samples(yielder, [(76, 0)] * 4 + [(10, 0)] + [(76, 0)] * 4), [None] * 9)
            self.assertEqual(self.run_samples(yielder, [(76, 0)]), ["yielded"])  # five in a row
            self.assertTrue(yielder.yielding and tmp.exists())
            self.assertEqual(self.held, ["the computer is busy (GPU 76%)"])
            self.assertEqual(self.events, ["stop", "yielded"])
            self.assertEqual(self.run_samples(yielder, [(5, 0)] * 9 + [(80, 0)] + [(5, 0)] * 9), [None] * 19)
            self.assertEqual(self.run_samples(yielder, [(5, 0)]), ["resumed"])
            self.assertFalse(yielder.yielding or tmp.exists())
            self.assertEqual((self.held[-1], self.events[-2:]), (None, ["start", "resumed"]))
            # just back, its own catching up must not send it away again
            self.assertEqual(self.run_samples(yielder, [(90, 0)] * 8), [None] * 8)
        finally:
            shutil.rmtree(tmp.parent, ignore_errors=True)

    def test_its_own_thinking_is_not_someone_else(self):
        yielder = self.make()
        self.now[0] += 3600
        self.assertEqual(self.run_samples(yielder, [(95, 180)] * 12), [None] * 12)  # the model server is working
        self.assertEqual(self.run_samples(yielder, [(None, 0)] * 12), [None] * 12)  # no GPU counter
        self.assertEqual(self.events, [])

    def test_a_server_that_will_not_stop_or_start(self):
        yielder = self.make()
        self.now[0] += 3600
        self.server_ok = False
        self.assertEqual(self.run_samples(yielder, [(76, 0)] * 5), [None] * 5)
        self.assertEqual(self.held, ["the computer is busy (GPU 76%)", None])  # held, then let go
        self.server_ok = True
        self.assertEqual(self.run_samples(yielder, [(76, 0)] * 5)[-1], "yielded")
        self.server_ok = False
        self.assertEqual(self.run_samples(yielder, [(5, 0)] * 10)[-1], None)
        self.assertTrue(yielder.yielding)  # still aside: it tries again later
        self.server_ok = True
        self.assertEqual(yielder.resume(), "resumed")

    def test_a_restarted_daemon_remembers_it_stepped_aside(self):
        tmp = Path(tempfile.mkdtemp()) / "yielded.json"
        try:
            tmp.write_text('{"since": 500.0, "gpu": 76}')
            yielder = self.make(tmp)
            self.assertTrue(yielder.yielding)
            self.assertEqual(self.held, ["the computer is busy"])
            self.assertEqual(self.run_samples(yielder, [(5, 0)] * 10)[-1], "resumed")
        finally:
            shutil.rmtree(tmp.parent, ignore_errors=True)


class ModelMeterTest(unittest.TestCase):
    """Every model call is counted under the component that made it."""

    def test_calls_are_counted_by_caller(self):
        import threading
        from aether.components.lm.meter import Metered, ModelMeter
        from aether.components.lm.base import ModelError
        now = [0.0]
        meter = ModelMeter(clock=lambda: now[0])

        class Backend:
            url = "http://x"
            def chat(self, messages, tools=None):
                if messages[0]["content"] == "fail":
                    raise ModelError("offline")
                return ModelReply("ok", stats={"usage": {"prompt_tokens": 900, "completion_tokens": 40},
                                               "timings": {"cache_n": 600, "prompt_n": 300, "predicted_n": 40}})

        model = Metered(Backend(), meter)
        self.assertEqual(model.url, "http://x")  # the rest is the backend's own

        def work():
            model.chat([{"role": "user", "content": "hi"}])
            model.chat([{"role": "user", "content": "hi"}])
            with self.assertRaises(ModelError):
                model.chat([{"role": "user", "content": "fail"}])
        thread = threading.Thread(target=work, name="aether-Drives")
        thread.start()
        thread.join()
        now[0] = 3600.0
        report = meter.report()
        drives = report["by"]["Drives"]
        self.assertEqual((report["calls"], drives["calls"], drives["failed"]), (3, 3, 1))
        self.assertEqual((drives["prompt_tokens"], drives["cached_tokens"], drives["written_tokens"]), (1800, 1200, 80))
        self.assertEqual(report["hours"], 1.0)
        self.assertLess(report["busy_share"], 0.01)

    def test_the_default_model_is_metered(self):
        from aether.app.application import default_model
        from aether.components.lm.meter import Metered
        self.assertIsInstance(default_model(), Metered)

    def test_a_reply_has_a_length_cap(self):
        from aether.app.application import default_model
        model = default_model()
        backend = getattr(model, "backend", model)
        self.assertEqual(backend.options.get("max_tokens"), 2048)  # a runaway reply ends instead of timing out


class FakeEmbedder:
    """Sentence vectors by concept: sentences about the same thing point the same way."""
    CONCEPTS = {"gravity": ("moon", "tide", "tides", "apple", "falls", "pull", "pulls", "ground"),
                "tea": ("tea", "cup", "kettle"), "chess": ("knight", "bishop", "pawn")}
    spaces = {"en": True}

    def embed(self, text):
        words = text.lower().replace(".", " ").split()
        return {"en": [float(sum(w in group for w in words)) + 0.01 for group in self.CONCEPTS.values()]}

    def neighbors(self, words, k=6):
        return {}

    def close(self):
        pass


class AssociationsTest(unittest.TestCase):
    """Memory finds pairs alike in meaning but not in words, without a language model."""

    def test_alike_in_meaning_unlike_in_words(self):
        from aether.components.memory.longterm import MemoryStore
        now = [1000.0 * 86400]
        store = MemoryStore(":memory:", embedder=FakeEmbedder(), clock=lambda: now[0])
        old = store.store("An apple falls to the ground.", kind="note")
        store.store("I made a cup of tea with the kettle.", kind="note")
        now[0] += 3 * 86400
        new = store.store("The moon pulls the ocean tides.", kind="note")
        store.store("The moon pulls the ocean tides every night.", kind="note")  # the same thing again
        pairs = store.associations(recent_hours=48)
        self.assertEqual(pairs[0]["a"]["id"], old.id)
        self.assertIn("moon", pairs[0]["b"]["text"])
        self.assertGreaterEqual(pairs[0]["b"]["id"], new.id)
        self.assertEqual(pairs[0]["days_apart"], 3.0)
        self.assertGreater(pairs[0]["meaning"], 0.9)
        self.assertFalse(any(p["shared"] > 0.5 for p in pairs))
        self.assertFalse(any("tea" in p["a"]["text"] + p["b"]["text"] for p in pairs))
        self.assertNotIn(pairs[0]["key"], [p["key"] for p in store.associations(exclude={pairs[0]["key"]})])
        self.assertEqual(MemoryStore(":memory:").associations(), [])  # no vectors, no associations

    def test_the_scan_never_compares_whole_records(self):
        # 12-13: "b in fresh" ran the dataclass __eq__ 12 million times; in the background the scan passed
        # 30 s and held Memory and Drives up every 10 minutes
        from aether.components.memory import longterm
        now = [1000.0 * 86400]
        store = longterm.MemoryStore(":memory:", embedder=FakeEmbedder(), clock=lambda: now[0])
        for i in range(30):
            store.store(("moon tides n{}", "apple falls ground k{}", "tea cup kettle t{}", "knight bishop pawn c{}")[i % 4]
                        .format(i), kind="note")
            now[0] += 3600
        record_type = type(next(iter(store._records.values())))
        original = record_type.__eq__
        def refuse(self, other):
            raise AssertionError("the association scan compared whole records")
        record_type.__eq__ = refuse
        try:
            pairs = store.associations(recent_hours=48, limit=50)
        finally:
            record_type.__eq__ = original
        self.assertTrue(pairs)
        keys = [p["key"] for p in pairs]
        self.assertEqual(len(keys), len(set(keys)))  # each pair once, though both ends are fresh


class SubconsciousTest(Base):
    """Underneath, pairs are found and judged without the model; awake, the model thinks one over and
    its answer teaches the tiny network."""

    def setUp(self):
        super().setUp()
        store = self.app.memory.store
        store.embedder = FakeEmbedder()
        store.clock = lambda: self.clock.t
        store.store("An apple falls to the ground.", kind="note")
        self.clock.t += 86400
        store.store("From my reading of «Tides»: the moon pulls the ocean tides.", kind="note")
        store.store("我解了一題數論謎題（難度 1），用推理，答對了。 knight bishop", kind="note")
        drives = self.drives
        drives.reading_every = drives.play_cooldown = drives.making_cooldown = 10 ** 9
        drives.exam_every = drives.exam_first_after = 10 ** 9  # M36: no exam in the middle of this day
        drives.letter_every = drives.essay_every = drives.first_essay_after = 10 ** 9
        drives.experiment_every = 10 ** 9  # M31

    def test_it_incubates_without_the_model_and_muses_with_it(self):
        drives = self.drives
        model_calls = []
        chat = self.model.chat
        self.model.chat = lambda messages, tools=None: model_calls.append(1) or chat(messages, tools)
        drives.tick()  # the first look underneath
        state = drives.inner["subconscious"]
        self.assertEqual(model_calls, [])
        self.assertEqual(len(state["incubating"]), 1)
        self.assertIn("moon", state["incubating"][0]["b"]["text"])
        self.assertAlmostEqual(state["incubating"][0]["promise"], 1 - state["incubating"][0]["shared"], places=2)
        self.assertEqual(drives.subconscious_report()["scans"], 1)
        self.assertFalse(drives.incubate_due())  # not again within ten minutes
        self.assertIn("muse", self.away(15))  # alone: it thinks the pair over
        self.assertEqual(len(self.model.musings), 1)
        self.assertIn("apple falls", self.model.musings[0])
        self.assertIn("我把兩件事連在一起想：月亮牽動潮汐，和蘋果落地是同一種力。", self.memories("我把兩件事"))
        self.assertEqual(drives.intuition.updates, 1)
        self.assertTrue((self.tmp / "data" / "mind" / "intuition.json").exists())
        self.assertEqual(state["results"][-1]["fruitful"], True)
        self.assertEqual(self.app.identity.log.last("mused")["data"]["fruitful"], True)
        self.assertIn("thought over two memories together", drives.recently())
        self.assertEqual(state["incubating"], [])
        self.assertIn(state["results"][-1]["key"], state["mused"])
        self.assertNotIn("muse", self.away(60))  # every three hours at most
        drives.incubate()
        mused = state["results"][-1]["key"]
        self.assertNotIn(mused, [p["key"] for p in state["incubating"]])  # a pair is thought over once

    def test_no_link_is_learned_too(self):
        drives = self.drives
        self.model.muse_reply = "NONE"
        drives.incubate()
        promise = drives.inner["subconscious"]["incubating"][0]["promise"]
        before = drives.intuition.predict(__import__("aether.drives.subconscious", fromlist=["x"]).pair_features(
            drives.inner["subconscious"]["incubating"][0]))[0]
        entry = drives.muse()
        self.assertFalse(entry["fruitful"])
        self.assertEqual(self.memories("我把兩件事"), [])
        self.assertIn("found no real link", drives.recently())
        from aether.drives.subconscious import pair_features
        pair = {"meaning": 0.95, "shared": 0.0, "days_apart": 1.0, "a": {"kind": "note", "text": "An apple"},
                "b": {"kind": "note", "text": "From my reading of x"}}
        self.assertLess(drives.intuition.predict(pair_features(pair))[0], 0.06)  # it learned: no link
        self.assertGreater(promise, 0.5)

    def test_the_network_takes_over_as_it_learns(self):
        from aether.drives.subconscious import pair_features, prior
        drives = self.drives
        pair = {"meaning": 0.9, "shared": 0.0, "days_apart": 1.0, "a": {"kind": "note", "text": "我解了一題"},
                "b": {"kind": "note", "text": "From my reading of y"}}
        self.assertEqual(drives.judge(pair), round(prior(pair), 4))  # untrained: the plain rule
        for _ in range(drives.trust_after):
            drives.intuition.update(pair_features(pair), [0.0])  # such pairs never led anywhere
        self.assertLess(drives.judge(pair), 0.2)
        outlook = {e["what"]: e for e in drives.outlook()}
        self.assertEqual(outlook["muse"]["why"], "nothing incubating yet")


class ChessTurnTest(Base):
    def test_a_game_cut_off_before_the_engine_replied_lets_the_engine_move_first(self):
        drives = self.drives
        play = drives._play()
        play["chess"] = {"moves": ["e2e4"], "color": "white", "skill": 0}  # a restart came after its move
        play["turn"] = 2  # chess
        drives.play_something()
        calls = self.vm.chess_calls
        self.assertEqual(calls[0][:2], (["e2e4"], False))
        self.assertEqual(calls[1][:2], (["e2e4"], True))  # the engine answers first
        self.assertTrue(all(len(t["move"]) == 4 and t["ply"] % 2 == 1  # and Aether plays white again
                            for t in drives.inner["play"]["chess_last"]["thoughts"]))


    def test_draws_the_vm_does_not_call(self):
        """12-11: the VM ends a game only on mate or stalemate; a 128-ply game had no end in sight."""
        from unittest import mock
        drives = self.drives

        def answer(fen, over=False):
            value = {"fen": fen, "over": over, "legal": ["a1a2"], "turn": "white", "result": None, "reply": "h7h6"}
            return mock.Mock(wait=lambda timeout: mock.Mock(ok=True, value=value))
        with mock.patch.object(drives, "request", return_value=answer("8/8/8/8/8/8/8/K6k w - - 100 90")):
            state = drives._chess(["e2e4"], engine=True)
        self.assertEqual((state["over"], state["result"], state["legal"]), (True, "fifty-move rule", []))
        with mock.patch.object(drives, "request", return_value=answer("8/8/8/8/8/8/8/K6k w - - 3 90")):
            self.assertFalse(drives._chess(["e2e4"], engine=True)["over"])
            self.assertEqual(drives._chess(["e2e4"] * (drives.chess_max_plies - 1), engine=True)["result"], "too long")


class MeterActiveTest(unittest.TestCase):
    def test_its_own_model_use_is_known(self):
        from aether.components.lm.meter import Metered, ModelMeter
        clock = [100.0]
        meter = ModelMeter(clock=lambda: clock[0])
        self.assertFalse(meter.active())
        seen = []

        class Backend:
            def chat(self, messages, tools=None):
                seen.append(meter.active())  # during the call
                return ModelReply("ok")
        Metered(Backend(), meter).chat([])
        self.assertEqual(seen, [True])
        self.assertTrue(meter.active())    # a moment after
        clock[0] += 120
        self.assertFalse(meter.active())


class ChessBriefTest(unittest.TestCase):
    def test_a_long_first_answer_is_not_sent_back_whole(self):
        from aether.drives.play import _brief
        ramble = "Let me think about every line. " * 2000 + "\nTHINK: the bishop is free\nMOVE: f2f3"
        self.assertEqual(_brief(ramble), "THINK: the bishop is free\nMOVE: f2f3")
        self.assertLessEqual(len(_brief("x" * 50000)), 400)


class SleepWaitsOutAVisitTest(Base):
    """12-25: a visit began, she fell asleep 4 s later, and the visit's next message woke her after a minute."""

    def test_no_sleep_while_a_visitor_has_just_spoken(self):
        from aether.drives.component import Drives
        drives = self.drives
        should = Drives.should_sleep.__get__(drives)
        drives.needs["rest"] = 1.0
        away = drives.idle_before_sleep + 1
        drives.inner["last_visit"] = None
        self.assertTrue(should(away))
        drives.inner["last_visit"] = self.clock.t - 5
        self.assertFalse(should(away))
        drives.inner["last_visit"] = self.clock.t - 601
        self.assertTrue(should(away))


class ABrokenGameRestsTest(Base):
    """12-26: with the fixed image not yet installed, every story turn failed BAD_REQUEST and was tried twice more,
    20 min apart, each try booting the VM. A game the guest refuses now rests a day instead."""

    def test_a_refused_game_rests_and_others_play(self):
        drives = self.drives
        self.assertIn("story", drives._games())
        drives._play_story = lambda: (_ for _ in ()).throw(
            RuntimeError("BAD_REQUEST TypeError: expected str, bytes or os.PathLike object, not dict"))
        drives._play()["turn"] = drives._games().index("story")
        self.assertIsNone(drives.play_something())
        self.assertNotIn("story", drives._games())
        self.assertEqual(drives._play()["failed"], 0)
        self.clock.t += drives.play_broken_rest + 1
        self.assertIn("story", drives._games())

    def test_a_vm_hiccup_still_retries(self):
        drives = self.drives
        drives._play_story = lambda: (_ for _ in ()).throw(RuntimeError("AGENT_UNAVAILABLE if.send: timed out"))
        drives._play()["turn"] = drives._games().index("story")
        drives.play_something()
        self.assertIn("story", drives._games())
        self.assertEqual(drives._play()["failed"], 1)
