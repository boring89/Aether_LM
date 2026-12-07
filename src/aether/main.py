import logging

from aether.app.application import Application
from aether.config.settings import WORKSPACE_DIR
from aether.infrastructure.logging import configure


HELP = """commands:
  /health          component health (and components suspended by the watchdog)
  /tasks           recent internal tasks
  /memory [query]  search long-term memory (recent memories without a query)
  /journal         recent changes to workspace files
  /rollback <id>   undo one change from the journal
  /audit [verify]  recent security decisions, or check the audit chain
  /resume <name>   resume a component the watchdog suspended
  exit"""


def ask_approval(request: dict) -> bool:
    print(f"\n  ⚠ {request['component']} wants {request['capability']} {request['params']}")
    print(f"    reason: {request['reason']}")
    try:
        answer = input("    allow? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    return answer in ("y", "yes")


def show_journal(app: Application) -> None:
    entries = app.filesystem.journal.recent(15)
    if not entries:
        print("  no changes yet")
    for e in entries:
        undone = " (undone)" if e.rolled_back else ""
        print(f"  #{e.id:<4} {e.op:<8} {e.path:<30} by {e.requester or '?'}{undone} {e.note}")


def rollback(app: Application, argument: str) -> None:
    if not argument.isdigit():
        print("  usage: /rollback <journal id>")
        return
    result = app.ui.request("FileSystem.Rollback", {"id": int(argument)}).wait(10)
    print(f"  {result.message or result.code}")


def show_audit(app: Application, argument: str) -> None:
    audit = app.security.audit
    if argument == "verify":
        ok, message = audit.verify()
        print(f"  {'OK' if ok else 'BROKEN'}: {message}")
        return
    for e in audit.entries(limit=15):
        what = e.get("capability") or e.get("target") or ""
        detail = e.get("code") or e.get("reason") or ""
        print(f"  {e['seq']:<5} {e['kind']:<18} {e.get('component', e.get('approver', '')):<11} "
              f"{what:<24} {e.get('outcome', '')} {detail}"[:150])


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
                for name, reason in app.core.suspended().items():
                    print(f"  ⚠ {name} suspended: {reason}  (/resume {name})")
                continue

            if command == "/journal":
                show_journal(app)
                continue

            if command == "/rollback":
                rollback(app, argument.strip())
                continue

            if command == "/audit":
                show_audit(app, argument.strip())
                continue

            if command == "/resume":
                name = argument.strip()
                try:
                    app.core.resume(name)
                    print(f"  resumed {name}")
                except KeyError:
                    print(f"  no component named {name!r}")
                continue

            if command == "/tasks":
                show_tasks(app)
                continue

            if command == "/memory":
                show_memory(app, argument.strip())
                continue

            if not msg.strip():
                continue

            print(app.chat(msg, on_approval=ask_approval))

    finally:
        app.stop()


if __name__ == "__main__":
    main()
