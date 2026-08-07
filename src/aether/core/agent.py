from aether.tools.registry import ToolRegistry
from aether.tools.filesystem import ReadFileTool

class Agent:

    def __init__(
            self, 
            model, 
            memory,
            tools=None
    ):

        self.model = model
        self.memory = memory
        self.tools = tools

    def chat(self, message):

        self.memory.add_user(message)

        response = self.model.chat(
            self.memory.get_messages()
        )

        self.memory.add_assistant(response)

        return response

    def get_tool_description(self):

        if not self.tools:
            return ""

        result = []

        for tool in self.tools.list_tools():

            result.append(
                f"{tool.name}: {tool.description}"
            )

        return "\n".join(result)