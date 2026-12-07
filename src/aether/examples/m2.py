"""M2 demo: Aether creates, runs and finishes an internal task by itself.

Needs llama-server on AETHER_MODEL_URL. Everything is kept in a temporary
directory, so it does not touch your data/ or workspace.

    PYTHONPATH=src .venv/bin/python -m aether.examples.m2
"""

from __future__ import annotations

import logging
import sys
import tempfile
import time
from pathlib import Path

from aether.app.application import Application
from aether.components.tasks import TaskStatus
from aether.core import AbstractComponent
from aether.habitat import sandbox_available
from aether.infrastructure.logging import configure
from aether.security import Operation


NOTE = """2026-12 Aether 週會紀錄
時間：12 月 11 日（週五）15:00
出席：YuanChi
決議：
1. M2 Internal Cognition 本週完成，下週開始 M3 Safety Core。
2. 主模型維持 Qwen3.5-9B，thinking 預設關閉。
待辦：把 MiMo-V2.6-Distill 加進評測比較。
"""


class Observer(AbstractComponent):
    """Prints Aether's internal events as they happen."""

    name = "Observer"

    def define(self, dmz):
        dmz.subscribe("Workspace.*", "Tasks.Created", "Tasks.Started", "Tasks.Completed",
                      "Tasks.Failed", "Memory.Stored")

    def on_data(self, handle):
        value = dict(handle.value)
        detail = value.get("path") or value.get("goal") or value.get("id")
        line = f"  [{time.strftime('%H:%M:%S')}] {handle.name:<20} {str(detail)[:70]}"
        if handle.name in ("Tasks.Completed", "Tasks.Failed"):
            line += f"\n{'':14}-> {value.get('result', '')[:200]}"
        print(line, flush=True)


def main() -> int:
    configure(logging.WARNING)

    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp) / "workspace"
        app = Application(workspace=workspace, data_dir=Path(tmp) / "data", autonomy=True,
                          habitat=sandbox_available())
        app.core.security.policy.allow("Observer", Operation.READ, "*")
        app.core.register(Observer())

        with app:
            print("Aether is running. Nobody is typing; dropping a file into the workspace…")
            (workspace / "meeting.txt").write_text(NOTE, encoding="utf-8")

            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                records = app.tasks.store.list()
                if records and all(r.status not in (TaskStatus.QUEUED, TaskStatus.RUNNING) for r in records):
                    break
                time.sleep(0.5)
            else:
                print("task did not finish within 5 minutes", file=sys.stderr)
                return 1

            print("\nLong-term memory now holds:")
            for record in app.memory.store.recent():
                print(f"  #{record.id} [{record.kind}] {record.text}")

            question = "我們週會決定下週要做什麼？"
            print(f"\nUser: {question}")
            print(f"Aether: {app.chat(question, timeout=120)}")

            done = [r for r in app.tasks.store.list() if r.status == TaskStatus.COMPLETED]
            print(f"\n{len(done)} internal task(s) completed without user input.")
            return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
