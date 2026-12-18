"""M43 S6: her chess look-ahead in the Spine: a correct move generator, a search that sees tactics, and the
suggestion shown to her before she chooses."""

from __future__ import annotations

import unittest

from aether.spine.chess import MATE, Position, Search, describe, perft, uci

from test_m24 import AppCase


class MovesTest(unittest.TestCase):
    def test_perft_matches_the_known_counts(self):  # the standard positions, castling, en passant, promotion
        for fen, depth, nodes in [
            (None, 3, 8902),
            ("r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1", 2, 2039),
            ("8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1", 3, 2812),
            ("r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1", 3, 9467),
            ("rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8", 2, 1486)]:
            self.assertEqual(perft(Position.from_fen(fen) if fen else Position.from_fen(), depth), nodes, fen)

    def test_fen_round_trip_and_uci(self):
        pos = Position.from_fen()
        for text in ("e2e4", "c7c5", "g1f3"):
            pos = pos.play(pos.parse(text))
        self.assertEqual(pos.fen(), "rnbqkbnr/pp1ppppp/8/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2")
        self.assertIsNone(pos.parse("e2e4"))  # not legal here


class SearchTest(unittest.TestCase):
    def test_finds_mate_in_one(self):
        seen = Search(seconds=2).look(Position.from_fen("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"))
        self.assertEqual(seen["moves"][0]["move"], "a1a8")
        self.assertEqual(describe(seen["moves"][0]["score"]), "mate in 1 for you")

    def test_takes_a_hanging_queen_and_does_not_hang_its_own(self):
        seen = Search(seconds=2).look(Position.from_fen("4k3/8/8/3q4/8/4N3/8/4K3 w - - 0 1"))
        self.assertEqual(seen["moves"][0]["move"], "e3d5")
        # black to move, the queen attacked by a pawn: it must not stay
        seen = Search(seconds=2).look(Position.from_fen("4k3/8/8/3q4/4P3/8/8/4K3 b - - 0 1"))
        self.assertGreater(seen["moves"][0]["score"], 500)  # it takes the pawn or moves away, still a queen up

    def test_mated_side_and_stalemate(self):
        mated = Position.from_fen("R5k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1")
        self.assertEqual(mated.legal(), [])
        self.assertTrue(mated.in_check())
        self.assertEqual(Search(seconds=1).look(mated)["moves"], [])
        self.assertTrue(describe(-MATE + 3).startswith("you are mated"))

    def test_a_deadline_still_gives_the_last_finished_depth(self):
        seen = Search(seconds=60, max_nodes=3000).look(Position.from_fen(), top=2)  # cut short by the node cap
        self.assertGreaterEqual(seen["depth"], 1)
        self.assertLess(seen["depth"], 4)
        self.assertEqual(len(seen["moves"]), 2)
        self.assertTrue(all(m["score"] is not None for m in seen["moves"]))


class DecodeTest(unittest.TestCase):
    def test_the_likeliest_reading_of_a_shifted_message(self):
        from aether.spine import cipher
        seen = cipher.look(cipher.shift_text("the storm broke the mast two days ago", -3))
        self.assertEqual(seen["readings"][0], {"shift": 3, "text": "the storm broke the mast two days ago",
                                               "score": seen["readings"][0]["score"]})
        self.assertEqual(len(seen["readings"]), 3)
        self.assertGreater(seen["readings"][0]["score"], seen["readings"][1]["score"])


class LookCapabilityTest(AppCase):
    def test_spine_looks_from_the_moves_so_far(self):
        result = self.drives.request("Spine.Look", {"moves": ["f2f3", "e7e5", "g2g4"], "seconds": 2.0}).wait(30)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.value["moves"][0]["move"], "d8h4")  # the fool's mate
        self.assertEqual(result.value["moves"][0]["says"], "mate in 1 for you")

    def test_spine_decodes(self):
        result = self.drives.request("Spine.Decode", {"text": "wkh rog oleudub"}).wait(30)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.value["readings"][0]["text"], "the old library")

    def test_an_illegal_move_is_refused(self):
        result = self.drives.request("Spine.Look", {"moves": ["e2e5"]}).wait(30)
        self.assertFalse(result.ok)


if __name__ == "__main__":
    unittest.main()
