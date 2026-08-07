from aether.app.application import Application


def main():

    app = Application()

    print("Aether_LM started")

    while True:

        msg = input("> ")

        if msg == "exit":
            break

        print(
            app.chat(msg)
        )


if __name__ == "__main__":
    main()