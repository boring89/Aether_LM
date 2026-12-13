"""Aether looks in its own record before saying what it did or said (12-10)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether.components.lm.component import AetherLM
from aether.identity.search import read_titles, search_log, search_said, terms

T = 1796848404.0
LOG = [{"time": T, "kind": "read", "data": {"title": "IB Psychology/Social Responsibility", "source": "enwikibooks"}},
       {"time": T + 60, "kind": "mood", "data": {"label": "calm"}},
       {"time": T + 120, "kind": "read", "data": {"title": "三國志演義 (Guanzhong Luo)", "source": "gutenberg"}},
       {"time": T + 180, "kind": "made", "data": {"what": "Parallel vs sequential", "ok": True}}]


class SearchTest(unittest.TestCase):
    def test_terms_leave_out_the_words_of_the_question(self):
        self.assertEqual(terms("你讀過三國嗎？"), {"三國"})
        self.assertEqual(terms("Did you read anything about psychology?"), {"anything", "psychology"})
        self.assertIn("3200", terms("差了 3200 倍"))

    def test_the_whole_log_by_words_in_either_language(self):
        self.assertIn("IB Psychology", search_log(LOG, "Did you read about psychology?")[0])
        self.assertIn("三國志演義", search_log(LOG, "你讀過三國嗎？")[0])
        self.assertIn("Parallel", search_log(LOG, "the parallel program")[0])
        self.assertEqual(search_log(LOG, "calm"), [])  # moods are not doings
        self.assertEqual(search_log(LOG, "你好嗎"), [])

    def test_what_it_said_first_not_a_later_doubt(self):
        rows = [(85, "結果：10 個 token 只花了 0.04 毫秒，加速比達到了 3200 多倍！" + "其他的話" * 50),
                (94, "我並不太確定是否真的說過「10 個 token 差了 3200 倍」這個數字。"),
                (96, "我們談了別的事。")]
        said = search_said(rows, "你剛才提到 10 個 token 差了 3200 倍")
        self.assertIn("3200 多倍", said[0])
        self.assertEqual(len(said), 2)
        self.assertEqual(search_said(rows, "今天天氣如何"), [])

    def test_titles_from_reading_notes(self):
        self.assertEqual(read_titles(["我讀了《IB Psychology/Social Responsibility》（enwikibooks）：社會責任…",
                                      "I read «Moby Dick» today", "我讀了《IB Psychology/Social Responsibility》"]),
                         ["IB Psychology/Social Responsibility", "Moby Dick"])


def ticket(value):
    return mock.Mock(ok=True, wait=lambda timeout: mock.Mock(ok=True, value=value))


class OnRecordTest(unittest.TestCase):
    def lm(self, searched=(), memories=(), said=()):
        stub = mock.Mock(retrieve_timeout=5)
        stub._record_about.return_value = []
        stub._allowed.return_value = True
        stub._said_about.return_value = list(said)
        stub._program_about.return_value = None
        stub._known_about.return_value = []  # M31: the knowledge map, tested in test_m31_knowledge
        stub._noted_titles = lambda text: AetherLM._noted_titles(stub, text)

        def request(name, params):
            if name == "Memory.Search":
                return ticket([{"text": m} for m in memories])
            return ticket(search_log(LOG, params["query"], params.get("limit", 6)) if searched is None
                          else list(searched))
        stub.request.side_effect = request
        return stub

    def test_a_chinese_question_finds_an_english_reading_through_its_note(self):
        stub = self.lm(searched=None, memories=["我讀了《IB Psychology/Social Responsibility》（enwikibooks）：社會責任探討…"])
        said = AetherLM._on_record(stub, "[Claude, a visitor and not your user, says:] 你讀過心理學的書嗎？")
        self.assertIn("IB Psychology/Social Responsibility", said)
        self.assertIn("Answer from it", said)

    def test_nothing_found_says_nothing(self):
        """A search by words can miss; "no record" would make Aether deny what it did."""
        self.assertEqual(AetherLM._on_record(self.lm(), "你讀過心理學的書嗎？"), "")

    def test_you_said_brings_its_own_words(self):
        stub = self.lm(said=["加速比達到了 3200 多倍！"])
        said = AetherLM._on_record(stub, "不過你剛才第一次回我的時候，其實提到過一個數字：3200 倍。")
        self.assertIn("«加速比達到了 3200 多倍！»", said)
        self.assertIn("do not deny it", said)
        self.assertEqual(AetherLM._on_record(self.lm(said=["x"]), "今天天氣很好。"), "")

    def test_said_about_reads_the_whole_conversation_log(self):
        stub = mock.Mock()
        stub.memory.storage.conn = conn = sqlite3.connect(":memory:")
        conn.execute("create table messages (id integer primary key, role text, content text)")
        conn.executemany("insert into messages (role, content) values (?, ?)",
                         [("user", "比較一下"), ("assistant", "加速比達到了 3200 多倍！"), ("user", "你說 3200 倍？")])
        self.assertEqual(AetherLM._said_about(stub, "你說 3200 倍"), ["加速比達到了 3200 多倍！"])


    def test_asked_about_a_program_it_sees_the_real_code(self):
        """12-11: asked about its f-block program, it said the program derived electron configurations and pasted
        code it never wrote; the real one only printed "Unknown"."""
        stub = self.lm()
        stub._program_about.return_value = {"what": "f-block Element Explorer", "file": "m16.py", "reading": "Lanthanides",
                                            "ok": True, "code": "print('Unknown')", "output": "58 Unknown"}
        said = AetherLM._on_record(stub, "[Claude, a visitor and not your user, says:] 你的程式排出來的結果一樣嗎？")
        self.assertIn("print('Unknown')", said)
        self.assertIn("58 Unknown", said)
        self.assertIn("never show other code", said)
        self.assertIn("instead of agreeing", said)  # 12-11 14:10: it gave in to a wrong correction
        self.assertIn("say plainly that was wrong", said)  # 12-13: it kept to a story it had made up a turn before
        stub._program_about.assert_called_once_with("你的程式排出來的結果一樣嗎？", named=False)
        stub._program_about.reset_mock()
        stub._program_about.return_value = None
        AetherLM._on_record(stub, "我最好奇的是那個 Convergence Simulation：你是想模擬什麼？")
        stub._program_about.assert_called_once_with("我最好奇的是那個 Convergence Simulation：你是想模擬什麼？", named=True)


class ProgramAboutTest(unittest.TestCase):
    def test_by_title_else_the_newest(self):
        from aether.drives.component import Drives
        stub = mock.Mock(inner={"makes": [
            {"what": "Lanthanide Hardness Trend", "file": "m14.py", "code": "a", "output": "x"},
            {"what": "Note without code", "file": "m15.py"},
            {"what": "f-block Element Explorer", "file": "m16.py", "code": "b", "output": "y", "ok": True}]})
        self.assertEqual(Drives.program_about(stub, "the lanthanide hardness program")["file"], "m14.py")
        self.assertEqual(Drives.program_about(stub, "m14.py")["file"], "m14.py")
        self.assertEqual(Drives.program_about(stub, "你的程式怎麼樣")["file"], "m16.py")
        self.assertIsNone(Drives.program_about(mock.Mock(inner={"makes": []}), "x"))
        # 12-13: a question that names no program, only its title, looks it up by name and nothing else
        self.assertEqual(Drives.program_about(stub, "那個 f-block Element Explorer 在做什麼", named=True)["file"], "m16.py")
        self.assertEqual(Drives.program_about(stub, "m14.py 呢", named=True)["file"], "m14.py")
        self.assertIsNone(Drives.program_about(stub, "今天天氣很好", named=True))
        self.assertIsNone(Drives.program_about(stub, "a hardness test", named=True))  # one word of three


class VisitorReadingsTest(unittest.TestCase):
    def test_every_title_once(self):
        from aether.visitor import all_readings
        log = Path(tempfile.mkdtemp()) / "lifelog.jsonl"
        log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in LOG + LOG[:1]) + "\n", encoding="utf-8")
        self.assertEqual(all_readings(log), "«IB Psychology/Social Responsibility»; «三國志演義 (Guanzhong Luo)»")


if __name__ == "__main__":
    unittest.main()
