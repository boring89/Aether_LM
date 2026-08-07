from .storage import ConversationStorage

class ConversationMemory:

    def __init__(self):

        self.storage = ConversationStorage()
        self.messages = self.storage.load_messages()

        if not self.messages:

            system_message = {
                "role": "system",
                "content":
                "You are Aether, a personal AI assistant. "
                "You help users with programming, engineering, "
                "research, and problem solving. "
                "Be precise and explain your reasoning clearly."
            }

            self.messages.append(system_message)

            self.storage.save_message(
                "system",
                system_message["content"]
            )

            
    def add_user(self, content):

        message = {
            "role": "user",
            "content": content
        }

        self.messages.append(message)

        self.storage.save_message(
            "user",
            content
        )

    def add_assistant(self, content):

        message = {
            "role": "assistant",
            "content": content
        }

        self.messages.append(message)

        self.storage.save_message(
            "assistant",
            content
        )

    def get_messages(self):

        for msg in self.messages:
            assert isinstance(msg, dict)
            assert "role" in msg
            assert "content" in msg

        return self.messages