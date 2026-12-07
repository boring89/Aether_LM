import logging

from aether.app.application import Application
from aether.infrastructure.logging import configure


def main():

    configure(logging.WARNING)

    app = Application()
    app.start()

    print("Aether started  (/health, exit)")

    try:
        while True:

            try:
                msg = input("> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break

            if msg == "exit":
                break

            if msg == "/health":
                for name, health in app.core.check_health().items():
                    status = "ok" if health.healthy else health.reason
                    print(f"  {name:<10} {health.state:<8} errors={health.error_count} {status}")
                continue

            if not msg.strip():
                continue

            print(app.chat(msg))

    finally:
        app.stop()


if __name__ == "__main__":
    main()
