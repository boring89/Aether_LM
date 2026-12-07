"""M10: how much perception work needs the LLM, and is the rest any good?

Everything is generated on this machine:
- images are rendered by the Vision helper (documents, desktop screenshots,
  pictures without text);
- speech comes from macOS's ``say`` (English and Chinese voices);
- screen frames come from a scripted session on the simulated desktop,
  analyzed by the Eye's rules.

Each item has an expected result, so quality is measured along with the path
taken.

    PYTHONPATH=src .venv/bin/python -m aether.evals.perception_eval
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from aether.body import Motor
from aether.config.settings import DATA_DIR
from aether.eye import Eye, TextScreenAnalyzer
from aether.hal import Frame, SimulatedDriver
from aether.perception import ImageScreenAnalyzer, PerceptionRouter, VisionKit, say
from aether.perception.audio import to_wav

RESULTS_DIR = DATA_DIR / "evals"

DOCUMENTS = (
    ("Invoice 2026-118\nTotal: 4,250 TWD\nDue: Friday", ("4,250", "Friday")),
    ("Meeting moved to 4pm\n會議改到星期五下午四點", ("4pm", "星期五")),
    ("Shopping\n- milk\n- eggs\n- 豆腐", ("milk", "eggs", "豆腐")),
    ("Flight BR 0198 departs 09:40 from gate C6", ("0198", "C6")),
    ("提醒：牙醫預約 週五 上午十點", ("牙醫", "十點")),
    ("Wi-Fi password is on the fridge, not here", ("fridge",)),
    ("Quarterly report\nRevenue +12% year on year", ("12%", "Revenue")),
    ("電費帳單 1,380 元 12 月 20 日前繳", ("1,380", "20")),
)
PICTURES = (
    ("@circle 400 200 120 #dd2222", ("red", "circle")),
    ("@rect 200 100 400 200 #2255dd", ("blue",)),
    ("@circle 250 200 90 #22aa44\n@circle 550 200 90 #22aa44", ("green", "two")),
)
SPEECH = (
    ("Please call the dentist on Friday at ten.", None, ("dentist", "friday")),
    ("The meeting has moved to four in the afternoon.", None, ("meeting", "afternoon")),
    ("明天下午三點開會", "zh", ("三", "開會")),
    ("記得買牛奶和雞蛋", "zh", ("買牛奶", "雞蛋")),
)


def zh_voice() -> str | None:
    import subprocess
    for line in subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout.splitlines():
        if " zh_TW " in f" {line} ":
            return line.split("  ")[0].strip()
    return None


def screen_session(frames_out: list[Frame]) -> SimulatedDriver:
    """A short scripted session; every distinct frame is kept."""
    driver = SimulatedDriver()
    driver.files.write("budget.txt", base64.b64encode(b"rent 900\nfood 300").decode())
    driver.deliver("ann", "Lunch", "noon at the usual place?")
    motor, seen = Motor(driver), set()

    def keep():
        frame = driver.capture()
        if frame.number not in seen:
            seen.add(frame.number)
            frames_out.append(frame)

    keep()
    for step in (lambda: motor.type("weekly plan"), lambda: motor.press("Ctrl+S", "saved"),
                 lambda: motor.click_text("Files"), lambda: motor.click_text("budget.txt"),
                 lambda: motor.type("\ntravel 150"), lambda: motor.press("Ctrl+S"),
                 lambda: motor.click_text("Mail"), lambda: motor.click_text("ann: Lunch")):
        step()
        keep()
    return driver


def hits(text: str, expected) -> bool:
    low = text.lower()
    return all(e.lower() in low for e in expected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.parse_args(argv)
    vision, router = VisionKit(), PerceptionRouter()
    vlm_ready = router.vlm.available()
    rows: list[dict] = []

    def record(kind, item, percept, ok, expected):
        rows.append({"kind": kind, "item": item[:40], "handler": percept.handler, "used_llm": percept.used_llm,
                     "ok": ok, "ms": percept.ms, "text": percept.text[:160], "expected": list(expected)})
        mark = "ok " if ok else "BAD"
        print(f"  [{mark}] {kind:8s} {percept.handler:9s} {percept.ms:6d}ms  {item[:34]!r:38s} -> "
              f"{percept.text[:70]!r}")
        sys.stdout.flush()

    with tempfile.TemporaryDirectory(prefix="aether-perception-eval-") as tmp:
        tmp = Path(tmp)
        print("documents (text in images):")
        for i, (text, expected) in enumerate(DOCUMENTS):
            percept = router.image(vision.render(text, tmp / f"doc{i}.png", 800, 300, 22))
            record("document", text, percept, hits(percept.text, expected), expected)

        print("pictures without text:")
        for i, (shapes, expected) in enumerate(PICTURES):
            percept = router.image(vision.render(shapes, tmp / f"pic{i}.png", 800, 400))
            record("picture", shapes, percept, hits(percept.text, expected), expected)

        print("speech and silence:")
        voice = zh_voice()
        for i, (text, lang, expected) in enumerate(SPEECH):
            wav = say(text, tmp / f"speech{i}.wav", voice if lang == "zh" else None)
            percept = router.audio(wav)
            import difflib
            similar = difflib.SequenceMatcher(None, text.lower(), percept.text.lower()).ratio()
            percept.detail["similarity"] = round(similar, 2)
            record("speech", text, percept, hits(percept.text, expected), expected)
            print(f"           similarity to what was said: {similar:.2f}")
        for i, seconds in enumerate((1.0, 3.0)):
            import subprocess
            out = tmp / f"quiet{i}.wav"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            f"anoisesrc=d={seconds}:a=0.0005", str(tmp / f"q{i}.wav")], check=True)
            to_wav(tmp / f"q{i}.wav", out)
            percept = router.audio(out)
            record("silence", f"{seconds:.0f}s faint noise", percept, percept.handler == "silence", ())

        print("pixel screenshots of the desktop:")
        frames: list[Frame] = []
        screen_session(frames)
        pixels, rules = ImageScreenAnalyzer(vision), TextScreenAnalyzer()
        bare = lambda t: "".join(t.split())  # noqa: E731
        for frame in frames:
            png = vision.render(frame.text(), tmp / f"screen{frame.number}.png", 800, 430, 14)
            started = time.monotonic()
            seen = pixels.analyze(Frame(kind="pixels", width=800, height=430, number=frame.number,
                                        image=png.read_bytes()))
            truth = rules.analyze(frame)
            ok = (seen.app, bare(seen.title), bare(seen.status), seen.files()) == \
                 (truth.app, bare(truth.title), bare(truth.status), truth.files())
            router.counts["screen_ocr"] += 1
            from aether.perception import Percept
            record("screen", f"{truth.app}: {truth.status}", Percept("screen", "", "screen_ocr",
                   f"{seen.app} | {seen.title} | {seen.status}", ms=round((time.monotonic() - started) * 1000)),
                   ok, ())

        print("text screen frames (the Eye's rules):")
        eye_frames = len(frames)
        router.note_screen(eye_frames)
        print(f"  {eye_frames} frames analyzed by rules, no model")

    stats = router.stats()
    quality = Counter((r["kind"], r["ok"]) for r in rows)
    by_kind = {kind: f"{quality[(kind, True)]}/{quality[(kind, True)] + quality[(kind, False)]}"
               for kind in dict.fromkeys(r["kind"] for r in rows)}
    print(f"\nhandled by: {stats['by_handler']}")
    print(f"quality: {by_kind}")
    print(f"LLM used for {stats['llm']} of {stats['total']} perception items; "
          f"LLM-free share {stats['llm_free_share']:.0%}"
          + ("" if vlm_ready else "  (vision model not available: low-confidence images stayed unresolved)"))
    without_rules = stats["total"] - eye_frames
    print(f"without counting text frames: LLM for {stats['llm']} of {without_rules} "
          f"({1 - stats['llm'] / without_rules:.0%} LLM-free)")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"perception-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps({"stats": stats, "quality": by_kind, "items": rows}, ensure_ascii=False, indent=2))
    print(f"saved {out}")
    good = sum(r["ok"] for r in rows) / len(rows)
    return 0 if stats["llm_free_share"] >= 0.5 and good >= 0.8 else 1


if __name__ == "__main__":
    sys.exit(main())
