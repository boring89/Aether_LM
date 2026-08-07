from aether.models.llama_cpp import LlamaCppModel
from aether.memory import ConversationMemory
from aether.core.agent import Agent
from aether.config.settings import MODEL_URL

class Application:

    def __init__(self):

        self.model = LlamaCppModel(MODEL_URL)

        self.memory = ConversationMemory()

        self.agent = Agent(
            model=self.model,
            memory=self.memory
        )

    def chat(self, message):
        return self.agent.chat(message)