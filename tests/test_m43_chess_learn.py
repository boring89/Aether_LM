"""12-19: her chess evaluation learned from games against herself (Texel tuning), kept only when it wins."""

import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.spine import chess, chess_learn as L
from aether.spine.component import SpineComponent

FENS = ["rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
        "8/8/4k3/8/8/3K4/4P3/8 b - - 0 1", "6k1/5ppp/8/8/8/8/5PPP/3Q2K1 w - - 0 1"]


class TableTest(unittest.TestCase):
    def test_it_starts_as_the_hand_written_evaluation(self):
        mine = L.make_eval(L.from_hand())
        for fen in FENS[:3]:
            pos = chess.Position.from_fen(fen)
            self.assertEqual(mine(pos), chess.evaluate(pos), fen)
        pos = chess.Position.from_fen(FENS[3])
        self.assertGreater(mine(pos), 800)  # a queen up

    def test_learning_moves_the_score_towards_the_results(self):
        # positions where white had an extra knight on e5 and always won; tuning raises what a knight there is worth
        _, feats = L.features(chess.Position.from_fen("4k3/8/8/4N3/8/8/8/4K3 w - - 0 1"))
        data = [(1.0, 0, feats)] * 50
        table = L.from_hand()
        tuned = L.tune(table, data, epochs=20)
        self.assertLess(L.error(tuned, data), L.error(table, data))
        self.assertGreater(tuned["eg"]["N"][4 * 8 + 4], table["eg"]["N"][4 * 8 + 4])

    def test_a_game_against_herself_ends_with_a_result_and_quiet_positions(self):
        result, quiet = L.play_game(None, None, seed=3, nodes=150, plies=60)
        self.assertIn(result, (0.0, 0.5, 1.0))
        self.assertTrue(quiet)
        self.assertTrue(all(0 <= phase <= L.FULL_PHASE for phase, _ in quiet))


class PracticeTest(unittest.TestCase):
    def test_a_new_table_is_kept_only_when_it_wins(self):
        practice = L.Practice(seed=5, workers=1, nodes=120)
        real_match = L.match
        try:
            L.match = lambda *a, **k: 0.4
            done = practice.round(games=2, match_games=2, epochs=2)
            self.assertFalse(done["kept"])
            self.assertIsNone(practice.table)
            L.match = lambda *a, **k: 0.7
            done = practice.round(games=2, match_games=2, epochs=2)
        finally:
            L.match = real_match
        self.assertTrue(done["kept"])
        self.assertEqual(practice.generation, 1)
        self.assertGreater(done["positions"], 0)
        again = L.Practice(json.loads(json.dumps(practice.state())))
        self.assertEqual(again.table, practice.table)
        self.assertEqual(len(again.data), len(practice.data))


class SpineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.spine = SpineComponent(self.tmp)
        self.spine.on_initialize()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_her_look_uses_the_table_she_kept(self):
        self.assertIsNone(self.spine.chess_evaluation())
        table = L.from_hand()
        table["mg"]["N"] = [v + 500 for v in table["mg"]["N"]]  # she has come to think knights are worth a lot
        (self.tmp / "chess.json").write_text(json.dumps({"table": table, "generation": 1}))
        mine = self.spine.chess_evaluation()
        self.assertIsNotNone(mine)
        self.assertGreater(mine(chess.Position.from_fen()), -1)
        seen = self.spine.on_request("Spine.Look", {"moves": ["e2e4"], "seconds": 0.5}).value
        self.assertTrue(seen["moves"])

    def test_practice_runs_in_the_background_and_reports(self):
        rounds = []

        def quick(practice_self, *a, **k):
            rounds.append(1)
            return {"games": 4, "kept": True, "match": 0.6, "generation": 1}
        real = L.Practice.round
        L.Practice.round = quick
        try:
            started = self.spine.on_request("Spine.Practise", {"skill": "chess", "op": "start", "seconds": 91.0})
            self.assertTrue(started.value["started"])
            self.spine.chess_thread.join(30)
        finally:
            L.Practice.round = real
        status = self.spine.on_request("Spine.Practise", {"skill": "chess", "op": "status"}).value
        self.assertFalse(status["running"])
        self.assertGreater(status["last"]["rounds"], 0)
        self.assertTrue((self.tmp / "chess.json").exists())


if __name__ == "__main__":
    unittest.main()


from test_m24 import AppCase  # noqa: E402


class SleepChessTest(AppCase):
    def test_she_plays_herself_while_she_sleeps(self):
        import time
        drives = self.drives
        self.assertFalse(drives.chess_practice)  # off outside the daemon
        drives.chess_practice, drives.chess_seconds = True, 91.0
        real = L.Practice.round
        L.Practice.round = lambda practice_self, *a, **k: {"games": 4, "kept": False, "match": 0.5, "generation": 0}
        try:
            drives.fall_asleep()
            steps = drives.inner["asleep"]["steps"]
            self.assertEqual(steps[1], "chess")
            self.assertEqual(steps[-1], "chess_wait")
            began = time.monotonic()
            while drives.asleep() and time.monotonic() - began < 120:
                state = drives.inner["asleep"]
                drives.sleep_step()
                time.sleep(0.2)
        finally:
            L.Practice.round = real
        self.assertGreater(state["chess"]["games"], 0)
        self.assertEqual(self.app.identity.log.last("sleep")["data"]["chess"]["games"], state["chess"]["games"])
