from aether.models.llama_cpp import LlamaCppModel
from aether.memory import ConversationMemory
from aether.core.agent import Agent
from aether.config.settings import MEMORY_DB
from aether.config.settings import MODEL_URL


def main():

    model = LlamaCppModel(MODEL_URL)

    memory = ConversationMemory()

    agent = Agent(
        model=model,
        memory=memory
    )

    print("Aether_LM started")

    while True:

        message = input("> ")

        if message == "exit":
            break

        response = agent.chat(message)

        print(response)


if __name__ == "__main__":
    main()