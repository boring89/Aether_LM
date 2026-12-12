import sqlite3
import tempfile
import unittest
from pathlib import Path

from aether.components.lm.component import _memory_line
from aether.components.memory.longterm import MemoryStore
from aether.textutil import squeeze


class OriginTest(unittest.TestCase):
    def test_origin_is_kept_and_reloaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.db"
            store = MemoryStore(path)
            store.store("我的程式印出 49.4%", origin="saw")
            store.store("我想像莉茲會這樣說", origin="thought")
            store.conn.close()
            again = MemoryStore(path)
            origins = sorted(r.origin for r in again._records.values())
            self.assertEqual(origins, ["saw", "thought"])
            self.assertEqual(again.get(1).as_dict()["origin"], "saw")

    def test_an_old_database_gets_the_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, "
                         "kind TEXT NOT NULL, source TEXT NOT NULL, importance REAL NOT NULL, created REAL NOT NULL, "
                         "access_count INTEGER NOT NULL DEFAULT 0)")
            conn.execute("INSERT INTO memories (text, kind, source, importance, created) VALUES ('x', 'note', '', 0.5, 1)")
            conn.commit()
            conn.close()
            store = MemoryStore(path)
            self.assertEqual(store.get(1).origin, "")
            self.assertNotIn("origin", store.get(1).as_dict())

    def test_the_prompt_line_says_how_it_is_known(self):
        self.assertIn("my own thought", _memory_line({"text": "a dog", "origin": "thought", "created": 1797000000}))
        self.assertIn("saw it", _memory_line({"text": "49%", "origin": "saw"}))
        self.assertEqual(_memory_line({"text": "plain"}), "- plain")


class SqueezeTest(unittest.TestCase):
    def test_a_progress_bar_no_longer_hides_the_output(self):
        out = "Charlotte is 49.4% more likely\n" + "#" * 3000 + "| 650%\n"
        short = squeeze(out, 200, 200)
        self.assertIn("49.4%", short)
        self.assertIn("650%", short)
        self.assertLess(len(short), 200)

    def test_long_output_keeps_head_and_tail(self):
        out = "".join(f"line {i}\n" for i in range(2000))
        short = squeeze(out, 100, 100)
        self.assertTrue(short.startswith("line 0"))
        self.assertIn("line 1999", short)
        self.assertIn("left out", short)


if __name__ == "__main__":
    unittest.main()
