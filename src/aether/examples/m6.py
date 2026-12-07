"""M6 demo: Aether keeps watching the screen and reacts to what matters.

Needs llama-server on AETHER_MODEL_URL. The habitat gets a tiny disk quota, so
saving a note fails on screen. Nobody tells Aether: the Eye sees the error,
Attention turns it into a task, and Cognition looks and records it. Then the
user asks what happened.

    PYTHONPATH=src .venv/bin/python -m aether.examples.m6
"""

from __future__ import annotations

import logging
import sys
import tempfile
import time
from pathlib import Path

from aether.app.application import Application
from aether.components.tasks import TaskStatus
from aether.habitat import Limits, sandbox_available
from aether.infrastructure.logging import configure


def main() -> int:
    configure(logging.ERROR)
    habitat = sandbox_available()

    with tempfile.TemporaryDirectory() as tmp:
        app = Application(workspace=Path(tmp) / "workspace", data_dir=Path(tmp) / "data", autonomy=True,
                          habitat=habitat, body="habitat" if habitat else "simulated",
                          habitat_limits=Limits(disk_mb=0))  # every save will fail
        with app:
            print(f"body: {app.driver.name}; somebody types a note and presses Ctrl+S…")
            app.driver.type("給 M6 的筆記")
            app.driver.key("Ctrl+S")

            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                tasks = app.tasks.store.list()
                if tasks and all(t.status not in (TaskStatus.QUEUED, TaskStatus.RUNNING) for t in tasks):
                    break
                time.sleep(0.5)

            print("\nWhat the Eye saw (importance ≥ 0.3):")
            for change in app.eye.timeline:
                if change.importance >= 0.3:
                    print(f"  [{change.importance:.1f}] {change.summary}")
            print("\nTasks Aether started by itself:")
            for task in app.tasks.store.list():
                print(f"  #{task.id} {task.status} from {task.source}: {task.result[:150]}")
            print("\nMemory:")
            for record in app.memory.store.recent():
                print(f"  [{record.kind}] {record.text}")

            question = "剛剛螢幕上發生了什麼事？"
            print(f"\nUser: {question}")
            print(f"Aether: {app.chat(question, timeout=180)}")
            print(f"  [actions: {', '.join(app.ui.last_actions) or '-'}]")
            done = [t for t in app.tasks.store.list() if t.status == TaskStatus.COMPLETED and t.source == "Eye.Event"]
            return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
