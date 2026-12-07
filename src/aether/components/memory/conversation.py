from .storage import ConversationStorage


DEFAULT_SYSTEM_PROMPT = (
    "You are Aether, a personal AI assistant. "
    "You help users with programming, engineering, "
    "research, and problem solving. "
    "Be precise and explain your reasoning clearly."
)


class ConversationMemory:

    def __init__(self, storage=None, system_prompt=DEFAULT_SYSTEM_PROMPT, max_messages=40):

        self.storage = storage if storage is not None else ConversationStorage()
        self.messages = self.storage.load_messages()
        self.max_messages = max_messages

        if not self.messages:

            system_message = {
                "role": "system",
                "content": system_prompt
            }

            self.messages.append(system_message)

            self.storage.save_message(
                "system",
                system_message["content"]
            )

    def add_user(self, content):
        self._add("user", content)

    def add_assistant(self, content):
        self._add("assistant", content)

    def _add(self, role, content):

        self.messages.append({
            "role": role,
            "content": content
        })

        self.storage.save_message(role, content)

    def get_messages(self):
        """System prompt plus the most recent ``max_messages`` messages."""

        system = [m for m in self.messages[:1] if m["role"] == "system"]
        rest = self.messages[len(system):]

        if self.max_messages is not None:
            rest = rest[-self.max_messages:]

        return system + rest
