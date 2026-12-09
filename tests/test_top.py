"""``aether top``: the screen is built from the daemon's status and Aether's files, read-only."""

from __future__ import annotations

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from aether.top import clip, collect, lines, width


class TopTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        (self.data / "mind").mkdir()
        (self.data / "identity").mkdir()
        now = time.time()
        (self.data / "mind" / "drives.json").write_text(json.dumps({
            "doings": [[now - 600, "read 《Tide》"]],
            "play": {"chess_record": {"won": 1, "lost": 2, "drawn": 0, "skill": 1}, "chess": {"moves": ["e2e4"] * 6}},
            "makes": [{"ok": True}, {"ok": False}]}))
        (self.data / "identity" / "lifelog.jsonl").write_text(
            json.dumps({"time": now - 60, "kind": "made", "data": {"file": "m4.py", "what": "a chart", "ok": True}}) + "\n")
        (self.data / "daemon.log").write_text("2026-12-09 22:18:38,208 WARNING aether.Drives: play (chess) failed\n")
        self.status = {"up_hours": 2.0, "healthy": {"VM": False, "Drives": True}, "quarantined": {}, "inbox": 1,
                       "mood": {"label": "calm", "valence": 0.6, "arousal": 0.1}, "asleep": False,
                       "outlook": [{"what": "reading", "at": now + 1200, "why": ""},
                                   {"what": "quiz", "at": now + 60, "why": ""}],
                       "goals": ["Understand tides"], "model_use": {"calls": 3, "busy_share": 0.1, "hours": 2,
                                                                   "by": {"Drives": {"calls": 3}}}}

    def tearDown(self):
        shutil.rmtree(self.data, ignore_errors=True)

    def test_the_screen(self):
        screen = "\n".join(text for text, _ in lines(collect(self.data, status=self.status), 120))
        self.assertIn("unhealthy: VM", screen)
        self.assertLess(screen.index("quiz"), screen.index("reading"))  # soonest first
        self.assertIn("goal: Understand tides", screen)
        self.assertIn("read 《Tide》", screen)
        self.assertIn("made m4.py: a chart (ran)", screen)
        self.assertIn("programs 1/2 ran", screen)
        self.assertIn("chess 1-2-0 (engine 1), a game at move 4", screen)
        self.assertIn("Drives: play (chess) failed", screen)
        self.assertIn("model busy 10% of 2.0h, 3 calls (Drives 3)", screen)

    def test_the_other_views(self):
        d = collect(self.data, status=self.status)
        d["inner"]["play"]["chess"].update(board=" +---+\n | r |", thoughts=[
            {"ply": 5, "move": "f3g5", "think": "attack f7", "warned": True, "drop": 436}])
        d["inner"]["makes"][-1].update(file="m2.py", what="tides", code="print(1)\nprint(2)", output="1\n2",
                                       tests=[2, 2], kept=True)
        d["inner"]["play"]["story"] = {"game": "Advent.z5", "sessions": 2, "score": 36, "notes": "a well house",
                                       "transcript": ["> north\nYou are in a forest."]}
        chess = "\n".join(t for t, _ in lines(d, 120, "chess"))
        self.assertIn(" | r |", chess)
        self.assertIn("1.e2e4 e2e4 2.e2e4", chess)
        self.assertIn("f3g5   attack f7  ⚠ warned, kept f3g5  (gave away 4.4 pawns)", chess)
        programs = "\n".join(t for t, _ in lines(d, 120, "programs"))
        self.assertIn("its own tests 2/2, kept in its toolbox", programs)
        self.assertIn("    2  print(2)", programs)
        story = "\n".join(t for t, _ in lines(d, 120, "story"))
        self.assertIn("> north", story)
        self.assertIn("You are in a forest.", story)

    def test_not_running(self):
        def down():
            raise ConnectionRefusedError("no socket")
        screen = "\n".join(text for text, _ in lines(collect(self.data, status=down), 100))
        self.assertIn("Aether is not answering: no socket", screen)

    def test_chinese_takes_two_columns(self):
        self.assertEqual(width("我讀了ab"), 8)
        cut = clip("我讀了《傲慢與偏見》第八段", 10)
        self.assertLessEqual(width(cut), 10)
        self.assertTrue(cut.endswith("…"))


if __name__ == "__main__":
    unittest.main()
