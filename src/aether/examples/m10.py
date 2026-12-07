"""M10 demo: Aether sees and hears, mostly without the LLM.

Needs llama-server on AETHER_MODEL_URL (with --mmproj for the picture
question), whisper-cli and ~/models/ggml-base.bin. Three files appear in the
workspace: a receipt (image), a voice memo (speech from macOS ``say``), and a
picture with no text. The first two go to memory on-device with no LLM task;
then chat answers from memory and asks the vision model about the picture.

    PYTHONPATH=src .venv/bin/python -m aether.examples.m10
"""

from __future__ import annotations

import logging
import sys
import tempfile
import time
from pathlib import Path

from aether.app.application import Application
from aether.infrastructure.logging import configure
from aether.perception import VisionKit, say


def main() -> int:
    configure(logging.ERROR)
    vision = VisionKit()
    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp) / "ws"
        workspace.mkdir()
        app = Application(workspace=workspace, data_dir=Path(tmp) / "data", autonomy=True)
        with app:
            vision.render("Receipt\nCoffee beans 1kg  680 TWD\nPaid: credit card", workspace / "receipt.png")
            say("Reminder: the plumber comes on Thursday at nine in the morning.", workspace / "memo.wav")
            vision.render("@circle 300 200 100 #ff9900\n@rect 480 120 160 160 #3366cc", workspace / "shapes.png")

            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and app.perception.router.stats()["total"] < 3:
                time.sleep(0.5)
            print("Perceived on arrival (no LLM task):")
            for record in app.memory.store.recent():
                if record.kind == "perception":
                    print(f"  {record.text[:120]}")
            print(f"  tasks created: {len(app.tasks.store.list())}")

            for question in ("How much were the coffee beans, and when does the plumber come?",
                             "Look at shapes.png and tell me what shapes and colours it has."):
                print(f"\nUser: {question}")
                print(f"Aether: {app.chat(question, timeout=240)}")
                print(f"  [actions: {', '.join(app.ui.last_actions) or '-'}]")
            stats = app.perception.router.stats()
        print(f"\nperception: {stats['by_handler']}, LLM-free share {stats['llm_free_share']:.0%}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
