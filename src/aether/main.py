from aether.llm import chat

def main():
    print("Aether_LM started")

    while True:
        msg = input(">")

        if msg == "exit":
            break

        print(chat(msg))

if __name__ == "__main__":
    main()