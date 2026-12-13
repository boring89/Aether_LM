"""Shared sqlite helpers (12-13)."""

from __future__ import annotations

import sqlite3
import threading


def close_when_idle(conn: sqlite3.Connection, lock: threading.Lock | threading.RLock | None,
                    wait: float = 5.0) -> bool:
    """Close a connection that other threads use (``check_same_thread=False``) only once none of them is
    in a query: stop the running query (sqlite3_interrupt may be called from any thread), then close
    under the store's lock. If the lock is still held after ``wait`` seconds, leave the connection open:
    it closes when its last reference goes, after the thread that holds it returns.

    12-13 (long run): closing it under a running query crashed the daemon (SIGSEGV in
    _pysqlite_query_execute). Core had restarted a Library stuck 60 s in a search; on_stop closed the
    connection while the abandoned thread was still inside execute()."""
    try:
        conn.interrupt()
    except sqlite3.ProgrammingError:  # already closed
        return True
    if lock is None:
        return False
    if not lock.acquire(timeout=wait):
        return False
    try:
        conn.close()
    finally:
        lock.release()
    return True
