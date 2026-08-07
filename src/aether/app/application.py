from aether.models.llama_cpp import LlamaCppModel
from aether.memory import ConversationMemory
from aether.core.agent import Agent

from aether.config.settings import MODEL_URL

from aether.tools.registry import ToolRegistry
from aether.tools.filesystem import ReadFileTool


class Application:

    def __init__(self):

        self.model = LlamaCppModel(
            MODEL_URL
        )

        self.memory = ConversationMemory()


        self.tools = ToolRegistry()

        self.tools.register(
            ReadFileTool()
        )


        self.agent = Agent(
            model=self.model,
            memory=self.memory,
            tools=self.tools
        )


    def chat(self, message):

        return self.agent.chat(message)