class Agent:

    def __init__(self, model, memory):

        self.model = model
        self.memory = memory

    def chat(self, message):

        self.memory.add_user(message)

        response = self.model.chat(
            self.memory.get_messages()
        )

        self.memory.add_assistant(response)

        return response