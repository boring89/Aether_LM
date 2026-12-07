import sqlite3
from pathlib import Path


class ConversationStorage:
    """SQLite message log. ``path=":memory:"`` for tests."""

    def __init__(self, path: str | Path | None = None):
        if path is None:
            from aether.config.settings import CONVERSATION_DB
            path = CONVERSATION_DB

        # AetherLM owns this object; it may be created on one thread and used on
        # the component thread, but only ever by one thread at a time.
        self.conn = sqlite3.connect(str(path), check_same_thread=False)

        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                content TEXT NOT NULL
            )
            """
        )

        self.conn.commit()

    def save_message(self, role, content):

        self.conn.execute(
            """
            INSERT INTO messages (role, content)
            VALUES (?, ?)
            """,
            (role, content)
        )

        self.conn.commit()

    def load_messages(self):

        cursor = self.conn.execute(
            """
            SELECT role, content
            FROM messages
            ORDER BY id
            """
        )

        return [
            {
                "role": row[0],
                "content": row[1]
            }
            for row in cursor.fetchall()
        ]

    def close(self):
        self.conn.close()
