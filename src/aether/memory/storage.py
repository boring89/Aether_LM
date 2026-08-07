import sqlite3

from aether.config.settings import MEMORY_DB

class ConversationStorage:

    def __init__(self, path="data/conversation.db"):

        self.conn = sqlite3.connect(path)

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