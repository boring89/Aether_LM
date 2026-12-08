import logging

from aether.app.application import Application
from aether.config.settings import BODY, HABITAT, NETWORK, REHEARSE, SELFMOD, WORKSPACE_DIR
from aether.habitat import sandbox_available
from aether.infrastructure.logging import configure


HELP = """commands:
  /health          component health (and components suspended by the watchdog)
  /tasks           recent internal tasks
  /net             network gateway: rules and recent requests
  /mind            how requests were routed: reflex, focused tools, or the full LLM
  /identity        who Aether is: id, age, embodiments, and a check of the signed life log
  /mood            how Aether feels: its needs (social, curiosity, integrity, energy, competence, rest) and mood
  /dreams          what Aether dreamt in its last sleeps, and the thoughts it woke with
  /goals           goals Aether set for itself, their steps and how they ended
  /sleep           send Aether to sleep now (it tidies memory, replays surprises and dreams; talking wakes it)
  /self            Aether's proposed changes to its own code (/self show|apply|discard <id>)
  /vm              virtual machine world: state and snapshots (AETHER_BODY=vm)
  /mission <goal>  hand the Operator a goal to complete in the desktop world on its own
  /mail <from> | <subject> | <body>   deliver a mail into the world (as if from outside)
  /memory [query]  search long-term memory (recent memories without a query)
  /journal         recent changes to workspace files
  /rollback <id>   undo one change from the journal
  /audit [verify]  recent security decisions, or check the audit chain
  /resume <name>   resume a component the watchdog suspended
  /habitat [snapshot|restore <name>]   habitat status and snapshots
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


def habitat_command(app: Application, argument: str) -> None:
    if app.habitat is None:
        print("  habitat is off")
        return
    action, _, name = argument.partition(" ")
    if action in ("snapshot", "restore") and name:
        capability = "Habitat.Snapshot" if action == "snapshot" else "Habitat.Restore"
        result = app.ui.request(capability, {"name": name.strip()}).wait(60)
        print(f"  {result.message or result.code}")
        return
    for key, value in app.habitat.status().items():
        print(f"  {key:<11} {value}")
    print(f"  snapshots   {', '.join(app.habitat.habitat.snapshots()) or '-'}")


def show_tasks(app: Application) -> None:
    if app.tasks is None:
        print("  autonomy is off")
        return
    records = app.tasks.store.list(limit=15)
    if not records:
        print("  no tasks yet")
    for r in records:
        who = f"[{r.executor}] " if r.executor else ""
        print(f"  #{r.id:<4} {r.status:<9} {r.source:<22} {who}{r.goal[:60]}")
        if r.result:
            print(f"        -> {r.result[:100]}")


def show_memory(app: Application, query: str) -> None:
    store = app.memory.store
    stats = store.stats()
    print(f"  {stats['total']} memories ({stats['archived']} archived): {stats['episodic']} episodic, "
          f"{stats['semantic']} semantic, {stats['summaries']} summaries; vectors {'on' if stats['vectors'] else 'off'}")
    records = store.search(query, limit=8) if query else store.recent(8)
    if not records:
        print("  nothing found")
    for r in records:
        print(f"  #{r.id:<4} {r.kind:<10} {r.text[:90]}")


def main():

    configure(logging.WARNING)

    habitat = HABITAT and sandbox_available()
    app = Application(autonomy=True, habitat=habitat, network=NETWORK, body=BODY, selfmod=SELFMOD,
                      rehearse=REHEARSE)
    app.start()

    where = "inside the sandboxed habitat" if habitat else "UNSANDBOXED (AETHER_HABITAT=0 or no sandbox-exec)"
    print(f"Aether started; workspace {WORKSPACE_DIR} {where}  (/help for commands)")
    if app.vm is not None:
        print("world: a Linux VM with no network (/vm for its state)")
    print("network: " + ("on, through the gateway (/net for its log)" if NETWORK else "off (AETHER_NETWORK=1 to enable)"))

    notes_seen = 0.0
    try:
        while True:

            try:
                msg = input("> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break

            if app.drives is not None:  # M22: what Aether wanted to tell you while you were away
                for note in [n for n in app.drives.notes if n["time"] > notes_seen]:
                    print(f"  ✉ {note['text']}")
                    notes_seen = note["time"]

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
                for name, reason in app.core.supervisor.quarantined.items():
                    print(f"  ⚠ {name} quarantined: {reason}  (retried in {app.core.supervisor.cooloff(name):.0f}s)")
                if app.maintenance is not None:
                    report = app.maintenance.check()
                    files = report["files"]
                    print(f"  state: {'ok' if files['ok'] else files['problems']}  free {files['free_mb']} MB  "
                          f"snapshots {files['snapshots']}  model server "
                          f"{ {True: 'ok', False: 'DOWN', None: '-'}[report['model_server']] }")
                    if app.boot.get("repaired") or app.boot.get("lost"):
                        print(f"  repaired at start: {app.boot}")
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

            if command == "/habitat":
                habitat_command(app, argument.strip())
                continue

            if command == "/tasks":
                show_tasks(app)
                continue

            if command == "/net":
                if app.network is None:
                    print("  network is off (AETHER_NETWORK=1 to enable)")
                else:
                    status = app.network.on_request("Network.Status", None).value
                    print(f"  allow {status['allow_domains']} deny {status['deny_domains']} ports {status['ports']}")
                    for entry in status["recent"]:
                        print(f"  {entry['outcome']:<16} {entry['requester']:<9} {entry['url'][:70]}")
                continue

            if command == "/mind":
                if app.mind is None:
                    print("  the Mind is off")
                else:
                    stats = app.mind.router.stats.as_dict()
                    print(f"  routed {stats['routed']}: {stats['by_path']}  LLM-free {stats['llm_free_share']:.0%}"
                          f"  widened {stats['widened']}  learned {stats['learned']}")
                    for entry in stats["recent"][-5:]:
                        print(f"  {entry['path']:<8} {entry['intent']:<9} {entry['confidence']:.2f}  {entry['text']}")
                continue

            if command == "/self":
                if app.selfmod is None:
                    print("  self-modification is off (AETHER_SELFMOD=0 or not a git checkout)")
                    continue
                action, _, pid = argument.strip().partition(" ")
                if action == "show" and pid:
                    proposal = app.selfmod.proposals.get(pid.strip())
                    print(proposal.get("diff") or "  (no diff)" if proposal else f"  no proposal {pid.strip()}")
                    continue
                if action in ("apply", "discard") and pid:
                    name = "Self.Apply" if action == "apply" else "Self.Discard"
                    result = app.ui.request(name, {"id": pid.strip()}).wait(600)
                    print(f"  {result.status} {result.message or ''} {result.value or ''}")
                    continue
                for p in app.selfmod.proposals.values():
                    why = "; ".join(p.get("why") or [])[:100]
                    print(f"  {p['id']}  {p['status']:<8} {p['goal'][:60]}  {why}")
                continue

            if command == "/mood":
                if app.drives is None:
                    print("  no drives (nothing is kept)")
                else:
                    status = app.ui.request("Drives.Status", None).wait(10).value or {}
                    mood = status.get("mood", {})
                    print(f"  {mood.get('label')}  (valence {mood.get('valence')}, arousal {mood.get('arousal')})")
                    for need, level in sorted(status.get("needs", {}).items(), key=lambda kv: -kv[1]):
                        print(f"  {need:<11} {'█' * round(level * 20):<20} {level:.2f}")
                    print(f"  lessons drawn from surprises: {status.get('lessons', 0)}, "
                          f"waiting to be thought over: {status.get('unresolved', 0)}")
                continue

            if command in ("/dreams", "/goals", "/sleep"):
                if app.drives is None:
                    print("  no drives (nothing is kept)")
                elif command == "/sleep":
                    app.ui.request("Drives.Sleep", None).wait(10)
                    print("  Aether is falling asleep; say anything to wake it")
                else:
                    status = app.ui.request("Drives.Status", None).wait(10).value or {}
                    if command == "/dreams":
                        print(f"  slept {status.get('sleeps', 0)} times" + (" (asleep now)" if status.get("asleep") else ""))
                        for dream in status.get("dreams", []):
                            print(f"  {time.strftime('%m-%d %H:%M', time.localtime(dream['time']))}  {dream['dream']}")
                            if dream.get("insight"):
                                print(f"               -> {dream['insight']}")
                    else:
                        for goal in status.get("goals", []) or [{}]:
                            if not goal:
                                print("  no goals yet")
                                break
                            print(f"  #{goal['id']} [{goal['status']}] {goal['text']}"
                                  + (f"  => {goal['result']}" if goal.get("result") else ""))
                            if goal.get("why"):
                                print(f"       why: {goal['why']}")
                            for step in goal.get("steps", []):
                                print(f"       - ({step['kind']}, {step['status']}) {step['text']}")
                continue

            if command == "/identity":
                if app.identity is None:
                    print("  no identity (nothing is kept)")
                else:
                    print("  " + app.identity.prompt().replace("\n", "\n  "))
                    ok, message = app.identity.log.verify()
                    print(f"  life log: {'valid' if ok else 'INVALID'} ({message})")
                continue

            if command == "/vm":
                if app.vm is None:
                    print("  no VM world (AETHER_BODY=vm after python -m aether.vm.provision)")
                else:
                    print(f"  {app.vm.status()}  snapshots: {', '.join(app.vm.vm.snapshots()) or 'none'}")
                continue

            if command == "/mission":
                try:
                    print(f"  mission queued as task #{app.mission(argument.strip())} (/tasks to follow it)")
                except RuntimeError as exc:
                    print(f"  {exc}")
                continue

            if command == "/mail":
                parts = [p.strip() for p in argument.split("|")]
                if app.driver is None or len(parts) != 3 or not all(parts):
                    print("  usage: /mail <from> | <subject> | <body>  (needs a desktop world)")
                else:
                    app.driver.deliver(*parts)
                    print("  delivered; the Eye will notice it")
                continue

            if command == "/memory":
                show_memory(app, argument.strip())
                continue

            if not msg.strip():
                continue

            print(app.chat(msg, on_approval=ask_approval))
            if app.ui.last_actions:
                print(f"  [actions: {', '.join(app.ui.last_actions)}]")

    finally:
        app.stop()


if __name__ == "__main__":
    main()
