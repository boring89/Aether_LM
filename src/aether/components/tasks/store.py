"""Persistent task records (M2)."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from ...dbutil import close_when_idle


class TaskStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


OPEN = (TaskStatus.QUEUED, TaskStatus.RUNNING)


@dataclass
class TaskRecord:
    id: int
    goal: str
    source: str
    requester: str
    priority: int
    status: TaskStatus
    context: str = ""
    parent: int | None = None
    depth: int = 0
    created: float = 0.0
    started: float | None = None
    finished: float | None = None
    result: str = ""
    executor: str = ""          # "" = the default executor (M8)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["status"] = str(self.status)
        return data


_COLUMNS = ("id, goal, source, requester, priority, status, context, parent, depth, created, started, finished, "
            "result, executor")


class TaskStore:
    """SQLite-backed task table; ``path=":memory:"`` for tests. Thread-safe."""

    def __init__(self, path: str | Path | None = None):
        if path is None:
            from aether.config.settings import TASKS_DB
            path = TASKS_DB

        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                goal TEXT NOT NULL,
                source TEXT NOT NULL,
                requester TEXT NOT NULL,
                priority INTEGER NOT NULL,
                status TEXT NOT NULL,
                context TEXT NOT NULL DEFAULT '',
                parent INTEGER,
                depth INTEGER NOT NULL DEFAULT 0,
                created REAL NOT NULL,
                started REAL,
                finished REAL,
                result TEXT NOT NULL DEFAULT '',
                executor TEXT NOT NULL DEFAULT ''
            )
            """
        )
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(tasks)")}
        if "executor" not in columns:  # a database from before M8
            self.conn.execute("ALTER TABLE tasks ADD COLUMN executor TEXT NOT NULL DEFAULT ''")
        self.conn.commit()

    def _row(self, row) -> TaskRecord:
        record = TaskRecord(*row)
        record.status = TaskStatus(record.status)
        return record

    def create(self, goal: str, source: str, requester: str, priority: int,
               context: str = "", parent: int | None = None, depth: int = 0, executor: str = "") -> TaskRecord:
        with self._lock:
            created = time.time()
            cursor = self.conn.execute(
                "INSERT INTO tasks (goal, source, requester, priority, status, context, parent, depth, created,"
                " executor) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (goal, source, requester, priority, TaskStatus.QUEUED, context, parent, depth, created, executor),
            )
            self.conn.commit()
            return TaskRecord(cursor.lastrowid, goal, source, requester, priority, TaskStatus.QUEUED,
                              context, parent, depth, created, executor=executor)

    def get(self, task_id: int) -> TaskRecord | None:
        with self._lock:
            row = self.conn.execute(f"SELECT {_COLUMNS} FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return None if row is None else self._row(row)

    def update(self, task_id: int, **fields) -> None:
        if not fields:
            return
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self._lock:
            self.conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", (*fields.values(), task_id))
            self.conn.commit()

    def list(self, statuses: tuple[str, ...] | None = None, limit: int = 20) -> list[TaskRecord]:
        query = f"SELECT {_COLUMNS} FROM tasks"
        args: tuple = ()
        if statuses:
            query += f" WHERE status IN ({', '.join('?' * len(statuses))})"
            args = tuple(statuses)
        query += " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self.conn.execute(query, (*args, limit)).fetchall()
        return [self._row(row) for row in rows]

    def next_queued(self) -> TaskRecord | None:
        with self._lock:
            row = self.conn.execute(
                f"SELECT {_COLUMNS} FROM tasks WHERE status = ? ORDER BY priority DESC, id LIMIT 1",
                (TaskStatus.QUEUED,),
            ).fetchone()
        return None if row is None else self._row(row)

    def find_open(self, goal: str) -> TaskRecord | None:
        with self._lock:
            row = self.conn.execute(
                f"SELECT {_COLUMNS} FROM tasks WHERE goal = ? AND status IN (?, ?) LIMIT 1",
                (goal, *OPEN),
            ).fetchone()
        return None if row is None else self._row(row)

    def count(self, status: str) -> int:
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM tasks WHERE status = ?", (status,)).fetchone()[0]

    def close(self) -> None:
        # 12-13: never under a query another thread is still running (see dbutil.close_when_idle)
        close_when_idle(self.conn, self._lock)
