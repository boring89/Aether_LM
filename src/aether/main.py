from aether.llm import chat
from aether.memory import ConversationMemory

def main():
    print("Aether_LM started")

    memory = ConversationMemory()

    while True:
        msg = input(">")

        if msg == "exit":
            break

        memory.add_user(msg)

        print(memory.get_messages())
        response = chat(memory.get_messages())

        # memory.add_assistant(response)
        print(response)

if __name__ == "__main__":
    main()