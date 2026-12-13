"""Mark the memories that wrote a visitor down as "the user" (12-13).

Until 12-13 Reflection wrote every User.Input line as "使用者：", so Claude's visits (12-10 to 12-12) were
consolidated as facts about the user. The user asked to keep these records but mark that it was not them: each
keeps its text and gets a correction in front, which Aether sees whenever it recalls one. Run with the daemon
stopped or about to be restarted; running it twice changes nothing.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

NOTE = "〔更正（12-13）：這則記憶裡的「使用者」其實是來訪的 Claude（訪客），不是照顧 Aether 的使用者。〕"
# facts from the visits of 12-10 20:16 (138-141, 458), 12-11 10:16 (216-219), 12-11 14:15 (247-250),
# 12-12 10:37 (370, 371, 373), 12-12 14:16 (415, 416); a musing built on two of them (256); and the copy of
# 12-08's first task (148), which still says "使用者 Claude 是台灣的開發者"
IDS = (138, 139, 140, 141, 148, 216, 217, 218, 219, 247, 248, 249, 250, 256, 370, 371, 373, 415, 416, 458)
# 12-13 10:07, the first visit after the fix: "使用者傾向於…順著補細節" described Aether's own habit, which Claude
# had pointed out; nobody but Claude had spoken
OWN_HABIT = "〔更正（12-13）：這則記的其實是 Aether 自己的習慣（來訪的 Claude 指出的），不是使用者的偏好；那段對話裡使用者沒有說話。〕"
NOTES = {**{record_id: NOTE for record_id in IDS}, 559: OWN_HABIT}


def main(path: str = "data/memory.db") -> int:
    conn = sqlite3.connect(path, timeout=30)
    changed = 0
    with conn:
        for record_id, note in NOTES.items():
            row = conn.execute("SELECT text FROM memories WHERE id = ?", (record_id,)).fetchone()
            if row is None or row[0].startswith(note):
                continue
            conn.execute("UPDATE memories SET text = ? WHERE id = ?", (f"{note}{row[0]}", record_id))
            changed += 1
    print(f"marked {changed} of {len(NOTES)} records")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
