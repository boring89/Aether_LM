class ConversationMemory:

    def __init__(self):
        self.messages = [
            {
                "role": "system",
                "content": (
                    "You are Aether, a personal AI assistant. "
                    "You help users with programming, engineering, "
                    "research, and problem solving. "
                    "Be precise and explain your reasoning clearly."
                )
            }
        ]

    def add_user(self, content):
        self.messages.append(
            {
                "role": "user",
                "content": content
            }
        )

    def add_assistant(self, content):
        self.messages.append(
            {
                "role": "assistant",
                "content": content
            }
        )

    def get_messages(self):
        return self.messages