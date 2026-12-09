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

    def set_system(self, content):
        """Replace the stored system prompt (the first message)."""
        row = self.conn.execute("SELECT id, role FROM messages ORDER BY id LIMIT 1").fetchone()
        if row and row[1] == "system":
            self.conn.execute("UPDATE messages SET content = ? WHERE id = ?", (content, row[0]))
            self.conn.commit()

    def delete_last(self, role, content):
        """Take back the newest message if it is this one (a question kept for later, M18)."""
        row = self.conn.execute("SELECT id, role, content FROM messages ORDER BY id DESC LIMIT 1").fetchone()
        if row and row[1] == role and row[2] == content:
            self.conn.execute("DELETE FROM messages WHERE id = ?", (row[0],))
            self.conn.commit()

    def load_messages(self, recent=None):
        """All messages, or (M18) the first one (the system prompt) plus the ``recent`` newest."""

        if recent is None:
            rows = self.conn.execute("SELECT role, content FROM messages ORDER BY id").fetchall()
        else:
            first = self.conn.execute("SELECT id, role, content FROM messages ORDER BY id LIMIT 1").fetchall()
            tail = self.conn.execute(
                "SELECT id, role, content FROM messages WHERE id > ? ORDER BY id DESC LIMIT ?",
                (first[0][0] if first else 0, recent)).fetchall()
            rows = [(r, c) for _, r, c in first + tail[::-1]]

        return [{"role": row[0], "content": row[1]} for row in rows]

    def count(self):
        return self.conn.execute("SELECT count(*) FROM messages").fetchone()[0]

    def close(self):
        self.conn.close()
