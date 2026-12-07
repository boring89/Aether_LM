import logging

from aether.app.application import Application
from aether.config.settings import WORKSPACE_DIR
from aether.infrastructure.logging import configure


HELP = """commands:
  /health          component health
  /tasks           recent internal tasks
  /memory [query]  search long-term memory (recent memories without a query)
  exit"""


def show_tasks(app: Application) -> None:
    if app.tasks is None:
        print("  autonomy is off")
        return
    records = app.tasks.store.list(limit=15)
    if not records:
        print("  no tasks yet")
    for r in records:
        print(f"  #{r.id:<4} {r.status:<9} {r.source:<22} {r.goal[:60]}")
        if r.result:
            print(f"        -> {r.result[:100]}")


def show_memory(app: Application, query: str) -> None:
    store = app.memory.store
    records = store.search(query, limit=8) if query else store.recent(8)
    if not records:
        print("  nothing found")
    for r in records:
        print(f"  #{r.id:<4} {r.kind:<10} {r.text[:90]}")


def main():

    configure(logging.WARNING)

    app = Application(autonomy=True)
    app.start()

    print(f"Aether started; watching {WORKSPACE_DIR}  (/help for commands)")

    try:
        while True:

            try:
                msg = input("> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break

            command, _, argument = msg.strip().partition(" ")

            if command == "exit":
                break

            if command == "/help":
                print(HELP)
                continue

            if command == "/health":
                for name, health in app.core.check_health().items():
                    status = "ok" if health.healthy else health.reason
                    print(f"  {name:<10} {health.state:<8} errors={health.error_count} {status}")
                continue

            if command == "/tasks":
                show_tasks(app)
                continue

            if command == "/memory":
                show_memory(app, argument.strip())
                continue

            if not msg.strip():
                continue

            print(app.chat(msg))

    finally:
        app.stop()


if __name__ == "__main__":
    main()
