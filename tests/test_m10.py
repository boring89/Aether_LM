"""M10 — Multimodal Cognition: most perception work needs no LLM."""

import array
import base64
import math
import tempfile
import unittest
import wave
from pathlib import Path

from helpers import wait_until
from test_m2 import RoleModel

from aether.app.application import Application
from aether.eye import TextScreenAnalyzer
from aether.hal import Frame, SimulatedDriver
from aether.perception import (
    ImageScreenAnalyzer, PerceptionError, PerceptionRouter, VisionKit, Whisper, media_kind, say, speech_ratio,
)

HAS_VISION = VisionKit.available()
HAS_WHISPER = Whisper().available()


def tone(path, seconds=1.0, amplitude=0.0, rate=16000):
    samples = array.array("h", (int(amplitude * 32767 * math.sin(2 * math.pi * 440 * i / rate))
                                for i in range(int(seconds * rate))))
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(rate)
        fh.writeframes(samples.tobytes())
    return path


class FakeVLM:
    def __init__(self, available=True):
        self._available, self.calls = available, []

    def available(self):
        return self._available

    def describe(self, path, question):
        self.calls.append(question)
        return "A red circle on a white background."


class NoWhisper(Whisper):
    def transcribe(self, wav, language="auto"):
        raise AssertionError("silence must never reach the speech model")


class AudioTest(unittest.TestCase):

    def test_energy_detector(self):
        with tempfile.TemporaryDirectory() as tmp:
            quiet, _ = speech_ratio(tone(Path(tmp) / "q.wav", amplitude=0.0))
            loud, seconds = speech_ratio(tone(Path(tmp) / "l.wav", amplitude=0.3, seconds=2))
        self.assertEqual(quiet, 0.0)
        self.assertGreater(loud, 0.9)
        self.assertAlmostEqual(seconds, 2.0)

    def test_silence_never_reaches_a_model(self):
        router = PerceptionRouter(vision=None, whisper=NoWhisper(), vlm=FakeVLM(False))
        with tempfile.TemporaryDirectory() as tmp:
            percept = router.audio(tone(Path(tmp) / "q.wav", amplitude=0.001))
        self.assertEqual((percept.handler, percept.text, percept.used_llm), ("silence", "", False))

    @unittest.skipUnless(HAS_WHISPER, "needs whisper-cli and ggml-base.bin")
    def test_speech_is_transcribed_on_device(self):
        router = PerceptionRouter(vlm=FakeVLM(False))
        with tempfile.TemporaryDirectory() as tmp:
            english = router.audio(say("Please call the dentist on Friday at ten.", Path(tmp) / "en.wav"))
            chinese = router.audio(say("明天下午三點開會", Path(tmp) / "zh.wav", voice="Meijia"
                                       if _voice("Meijia") else _zh_voice()))
        self.assertEqual(english.handler, "whisper")
        self.assertIn("dentist", english.text.lower())
        self.assertEqual(english.detail["language"], "en")
        self.assertEqual(chinese.detail["language"], "zh")
        self.assertTrue(any(word in chinese.text for word in ("三點", "三点", "開會", "开会")), chinese.text)
        self.assertFalse(english.used_llm or chinese.used_llm)


def _voice(name):
    import subprocess
    return name in subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout


def _zh_voice():
    import subprocess
    for line in subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout.splitlines():
        if " zh_TW " in f" {line} ":
            return line.split("  ")[0].strip()
    return None


@unittest.skipUnless(HAS_VISION, "needs swiftc (macOS Command Line Tools)")
class VisionTest(unittest.TestCase):

    def setUp(self):
        self.vision = VisionKit()
        self.tmp = Path(tempfile.mkdtemp(prefix="aether-m10-"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_text_in_images_needs_no_model(self):
        vlm = FakeVLM()
        router = PerceptionRouter(self.vision, vlm=vlm)
        image = self.vision.render("Invoice 2026-118\nTotal: 4,250 TWD\n請於週五前付款", self.tmp / "doc.png")
        percept = router.image(image)
        self.assertEqual((percept.handler, percept.used_llm), ("ocr", False))
        self.assertIn("4,250", percept.text)
        self.assertIn("週五", percept.text)
        self.assertEqual(vlm.calls, [])

    def test_pictures_without_text_escalate_and_questions_go_to_the_model(self):
        vlm = FakeVLM()
        router = PerceptionRouter(self.vision, vlm=vlm)
        shape = self.vision.render("@circle 400 200 120 #dd2222", self.tmp / "shape.png")
        percept = router.image(shape)
        self.assertIn(percept.handler, ("classify", "vlm"))
        if percept.handler == "vlm":
            self.assertTrue(percept.used_llm)
        asked = router.image(shape, question="What colour is the shape?")
        self.assertEqual((asked.handler, asked.used_llm), ("vlm", True))
        self.assertEqual(vlm.calls[-1], "What colour is the shape?")

        offline = PerceptionRouter(self.vision, vlm=FakeVLM(available=False)).image(shape, question="colour?")
        self.assertFalse(offline.confident)
        self.assertIn("no vision model", offline.detail["note"])

    def test_pixel_screens_read_like_text_screens(self):
        driver = SimulatedDriver()
        driver.files.write("budget.txt", base64.b64encode(b"rent 900\nfood 300").decode())
        driver.files.write("plan.txt", base64.b64encode(b"ship M10").decode())
        driver.deliver("ann", "Lunch", "noon?")
        pixels, text = ImageScreenAnalyzer(self.vision), TextScreenAnalyzer()

        def compare(clicks=()):
            for x, y in clicks:
                driver.click(x, y)
            frame = driver.capture()
            png = self.vision.render(frame.text(), self.tmp / f"s{frame.number}.png", 800, 430, 14)
            seen = pixels.analyze(Frame(kind="pixels", width=800, height=430, number=frame.number,
                                        image=png.read_bytes()))
            truth = text.analyze(frame)
            # OCR spacing is approximate ("(*= unread)" for "(* = unread)"): compare without spaces
            bare = lambda t: "".join(t.split())  # noqa: E731
            key = lambda s: (s.app, bare(s.title), bare(s.status), s.unread, s.files(),  # noqa: E731
                             [bare(e.text) for e in s.elements if e.kind == "message"], [bare(b) for b in s.body])
            self.assertEqual(key(seen), key(truth))
            return seen

        compare()
        files = compare([(9, 0)])
        tab = next(e for e in files.elements if e.kind == "tab" and e.text == "Mail")
        self.assertGreater(tab.x, 100)  # positions are pixels now
        compare([(17, 0)])
        compare([(2, 3)])
        compare([(9, 0), (4, 3)])


@unittest.skipUnless(HAS_VISION, "needs swiftc (macOS Command Line Tools)")
class WorkspaceMediaTest(unittest.TestCase):

    def test_new_media_becomes_memory_without_any_llm_task(self):
        from aether.components.lm import ModelReply
        model = RoleModel(task_replies=[ModelReply("summarised notes.bin")] * 3, chat_replies=[])
        vision = VisionKit()
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            app = Application(model, workspace=workspace, data_dir=":memory:", autonomy=True,
                              perception=PerceptionRouter(vision, whisper=NoWhisper(), vlm=FakeVLM(False)))
            with app:
                vision.render("Receipt: coffee 120 TWD", workspace / "receipt.png")
                tone(workspace / "silence.wav")
                (workspace / "notes.bin").write_bytes(b"\x00")
                self.assertTrue(wait_until(lambda: any("coffee" in r.text for r in app.memory.store.recent()), 15))
                time_for_tasks = wait_until(lambda: app.tasks.store.list(), 5)
                wait_until(lambda: app.perception.router.stats()["total"] == 2, 10)
                goals = [t.goal for t in app.tasks.store.list()]
                stats = app.perception.router.stats()
                memories = [r for r in app.memory.store.recent() if r.kind == "perception"]

        self.assertTrue(time_for_tasks)          # notes.bin is not media: it still became an LLM task
        self.assertEqual(len(goals), 1)
        self.assertIn("notes.bin", goals[0])     # ...but neither media file did
        self.assertEqual(stats["by_handler"], {"ocr": 1, "silence": 1})
        self.assertEqual(stats["llm_free_share"], 1.0)
        self.assertEqual(len(memories), 1)
        self.assertTrue(memories[0].text.startswith("圖片 receipt.png："))

    def test_unsupported_files_are_refused(self):
        self.assertIsNone(media_kind("x.txt"))
        with self.assertRaises(PerceptionError):
            PerceptionRouter(vlm=FakeVLM(False)).file("x.txt")


if __name__ == "__main__":
    unittest.main()
