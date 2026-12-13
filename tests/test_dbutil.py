"""12-13 (long run): a store's connection is never closed under a query another thread is running."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from aether.dbutil import close_when_idle

LONG_QUERY = "with recursive n(i) as (select 1 union all select i + 1 from n) select count(*) from n"


class CloseWhenIdleTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.lock = threading.Lock()

    def test_a_running_query_is_stopped_then_the_connection_closed(self):
        started, outcome = threading.Event(), {}

        def search():
            with self.lock:
                started.set()
                try:
                    self.conn.execute(LONG_QUERY).fetchone()  # endless until interrupted
                except sqlite3.OperationalError as exc:
                    outcome["error"] = str(exc)

        worker = threading.Thread(target=search)
        worker.start()
        started.wait(5)
        time.sleep(0.1)
        began = time.monotonic()
        self.assertTrue(close_when_idle(self.conn, self.lock, wait=5))
        self.assertLess(time.monotonic() - began, 3)
        worker.join(5)
        self.assertEqual(outcome.get("error"), "interrupted")
        with self.assertRaises(sqlite3.ProgrammingError):
            self.conn.execute("select 1")

    def test_a_lock_held_too_long_leaves_the_connection_open(self):
        release = threading.Event()

        def stuck():  # holds the store's lock without being in sqlite (e.g. a slow conversion)
            with self.lock:
                release.wait(10)
                self.conn.execute("select 1").fetchone()  # still works afterwards: nothing was closed

        worker = threading.Thread(target=stuck)
        worker.start()
        time.sleep(0.1)
        self.assertFalse(close_when_idle(self.conn, self.lock, wait=0.2))
        release.set()
        worker.join(5)
        self.assertEqual(self.conn.execute("select 2").fetchone(), (2,))

    def test_closing_twice_or_with_no_lock(self):
        self.assertTrue(close_when_idle(self.conn, self.lock))
        self.assertTrue(close_when_idle(self.conn, self.lock))
        other = sqlite3.connect(":memory:")
        self.assertFalse(close_when_idle(other, None))  # no lock to know it is idle: left to the last reference
        self.assertEqual(other.execute("select 3").fetchone(), (3,))


class LibraryRestartTest(unittest.TestCase):
    def test_the_library_closes_safely_under_a_stuck_search(self):
        from aether.library.store import Library

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.db"
            Library(path).close()
            reader = Library(path, readonly=True)
            started, outcome = threading.Event(), {}

            def search():
                with reader._lock:
                    started.set()
                    try:
                        reader.conn.execute(LONG_QUERY).fetchone()
                    except sqlite3.OperationalError as exc:
                        outcome["error"] = str(exc)

            worker = threading.Thread(target=search)
            worker.start()
            started.wait(5)
            time.sleep(0.1)
            reader.close()  # what on_stop does during Core's restart
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(outcome.get("error"), "interrupted")



class LibraryTitleSearchTest(unittest.TestCase):
    def test_the_title_match_scans_the_title_index_not_the_bodies(self):
        # 12-13 (long run): a Chinese query fell through to "title like '%…%'", which scanned the whole
        # 7.2 GB docs table (bodies inline) and held the Library past its 60 s hang timeout
        from aether.library.store import Library

        with tempfile.TemporaryDirectory() as tmp:
            library = Library(Path(tmp) / "library.db")
            library.add_many([("zhwiki", "zh", "特發性嗜睡症", "", "CC BY-SA", "一種睡眠障礙。"),
                              ("zhwiki", "zh", "嗜睡症", "", "CC BY-SA", "白天過度嗜睡。")])
            statements = []
            library.conn.set_trace_callback(statements.append)
            found = library.search("嗜睡")
            library.conn.set_trace_callback(None)
            self.assertEqual({d["title"] for d in found}, {"特發性嗜睡症", "嗜睡症"})
            like = [s for s in statements if " like " in s]
            self.assertTrue(like)
            for statement in like:
                plan = " ".join(r[3] for r in library.conn.execute("explain query plan " + statement))
                self.assertIn("USING INDEX docs_title", plan)
            library.close()


if __name__ == "__main__":
    unittest.main()
