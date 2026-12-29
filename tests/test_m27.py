"""M27: an offline library, and an Aether that reads when it is curious and alone."""

import random
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.drives.reading import search_words
from aether.drives.reading import CHOOSE_PROMPT, GOAL_DONE_PROMPT, GOAL_PROMPT, KEYWORDS_PROMPT, READ_PROMPT
from aether.library import Library, clean, parts
from aether.library import build
from aether.security import Budgets
from test_m22 import Clock

WIKI = """{{Infobox animal|name=Cat|image=Cat.jpg}}
The '''cat''' (''Felis catus'') is a small [[carnivore|carnivorous]] [[mammal]].<ref>Smith 2001</ref>
[[File:Cat poster.jpg|thumb|A cat]]
== Behaviour ==
Cats sleep 12 to 16 hours a day.<ref name="a"/> See [https://example.org this page].
* They groom.
{| class="wikitable"
| a || b
|}
== References ==
* Smith, J. (2001).
[[Category:Cats]]
[[de:Hauskatze]]"""


class WikitextTest(unittest.TestCase):
    def test_markup_goes_and_the_reading_stays(self):
        text = clean(WIKI)
        self.assertIn("The cat (Felis catus) is a small carnivorous mammal.", text)
        self.assertIn("Behaviour", text)
        self.assertIn("Cats sleep 12 to 16 hours a day. See this page.", text)
        self.assertIn("- They groom.", text)
        for gone in ("Infobox", "Smith", "Cat poster", "wikitable", "Category", "Hauskatze", "References", "<ref"):
            self.assertNotIn(gone, text)

    def test_chinese_conversion_markup(self):
        self.assertEqual(clean("-{zh-hans:软件;zh-hant:軟體}-與-{硬體}-"), "软件與硬體")


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.library = Library(self.tmp / "library.db")
        book = "\n".join(f"Chapter {i}. " + "The whale swam on. " * 200 for i in range(1, 6))
        self.library.add_many([
            ("enwiki", "en", "Homeostasis", "", "CC BY-SA 4.0",
             "Homeostasis is the state of steady internal conditions maintained by living systems. " * 30),
            ("zhwiki", "zh", "記憶", "", "CC BY-SA 4.0", "記憶是大腦儲存、保持和提取資訊的能力。" * 80),
            ("jawiki", "ja", "睡眠", "", "CC BY-SA 4.0", "睡眠とは、眠ることである。" * 200),
            ("gutenberg", "en", "Moby Dick (Herman Melville)", "", "Public domain", book)])

    def tearDown(self):
        self.library.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


class StoreTest(StoreCase):
    def test_search_in_several_languages_and_short_words(self):
        self.assertEqual(self.library.search("homeostasis")[0]["title"], "Homeostasis")
        self.assertEqual(self.library.search("提取資訊")[0]["title"], "記憶")
        self.assertEqual(self.library.search("記憶")[0]["title"], "記憶")  # two characters: by title
        self.assertEqual(self.library.search("睡眠", lang="ja")[0]["lang"], "ja")
        self.assertEqual(self.library.search("nothing like this at all"), [])

    def test_the_article_of_that_very_name_comes_first(self):
        self.library.add_many([("zhwiki", "zh", f"記憶的{w}", "", "CC BY-SA 4.0", "記憶記憶記憶。" * 300)
                               for w in ("演化", "研究", "障礙", "宮殿", "理論")])
        self.assertEqual(self.library.search("記憶")[0]["title"], "記憶")
        hits = self.library.search("記憶的研究")
        self.assertEqual(hits[0]["title"], "記憶的研究")
        self.assertEqual(len(hits), len({d["id"] for d in hits}))  # the exact hit is not listed twice

    def test_a_long_text_is_read_in_parts(self):
        hit = self.library.search("whale")[0]
        first = self.library.read(hit["id"])
        self.assertGreater(first["parts"], 1)
        self.assertTrue(first["text"].startswith("Chapter 1."))
        last = self.library.read(hit["id"], 999)
        self.assertEqual(last["part"], last["parts"])
        self.assertTrue(all(len(p) <= 4500 for p in parts("x" * 10_000)))

    def test_wandering_is_not_drowned_by_a_big_source(self):
        self.library.add_many([("enwikibooks", "en", f"Registry Hacks/{i}", "", "CC BY-SA 4.0", "regedit " * 400)
                               for i in range(300)])
        rng = random.Random(5)
        picks = [self.library.random(rng=rng)["source"] for _ in range(200)]
        self.assertLess(picks.count("enwikibooks"), 100)
        self.assertGreater(picks.count("gutenberg"), 20)

    def test_an_old_library_is_indexed_again_without_copies(self):
        import sqlite3
        conn = self.library.conn
        conn.execute("drop table docs_fts")
        conn.execute("create virtual table docs_fts using fts5(title, lead, tokenize='trigram')")
        conn.commit()
        self.library.close()
        self.library = Library(self.tmp / "library.db")
        self.assertIn("content=''", self.library.conn.execute(
            "select sql from sqlite_master where name='docs_fts'").fetchone()[0])
        self.assertEqual(self.library.search("提取資訊")[0]["title"], "記憶")
        self.library.add_many([("zhwiki", "zh", "記憶", "", "CC BY-SA 4.0", "新的記憶條目，內容不同。" * 50)])
        self.assertEqual([d["title"] for d in self.library.search("提取資訊")], [])  # the old row left the index
        self.assertEqual(self.library.search("新的記憶條目")[0]["title"], "記憶")

    def test_the_chosen_articles_in_many_languages_count_as_one_source(self):
        self.library.add_many([(f"{lang}wiki-chosen", lang, f"Life ({lang})", "", "CC BY-SA 4.0", "life " * 500)
                               for lang in ("en", "fr", "de", "es", "ru", "ar", "vi", "id", "it", "hi")])
        rng = random.Random(2)
        picks = [self.library.random(rng=rng)["source"] for _ in range(300)]
        chosen = sum(p.endswith("wiki-chosen") for p in picks)
        self.assertLess(chosen, 300 * 0.35)  # 1 of 5 sources, not 10 of 14

    def test_wandering_reads_an_index_not_the_whole_library(self):
        plan = self.library.conn.execute("explain query plan select source, lang, min(id), max(id) from docs "
                                         "group by source, lang").fetchall()
        self.assertIn("COVERING INDEX docs_source_lang", str(plan))  # 1.2M bodies once took over 60 s

    def test_a_chinese_compound_falls_back_to_its_head(self):
        self.library.add_many([("zhwiki", "zh", "熔岩", "", "CC BY-SA 4.0", "熔岩流是火山噴出的熔岩向外流動。" * 40)])
        self.assertIn("熔岩", [h["title"] for h in self.library.search("熔岩流長度", limit=5)])
        self.assertEqual(self.library.search("無此詞彙存在", limit=5), [])

    def test_random_and_stats(self):
        self.assertIsNotNone(self.library.random(rng=random.Random(1)))
        self.assertEqual(self.library.stats()["by_language"], {"en": 2, "zh": 1, "ja": 1})


class GutenbergTest(unittest.TestCase):
    def test_the_licence_header_and_footer_are_cut(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "raw").mkdir()
            (tmp / "raw" / "pg1.txt").write_text("Title: A Book\nAuthor: Someone\n*** START OF THE PROJECT GUTENBERG "
                                                  "EBOOK A BOOK ***\nOnce upon a time.\n*** END OF THE PROJECT "
                                                  "GUTENBERG EBOOK A BOOK ***\nLicence text")
            library = Library(tmp / "library.db")
            build.gutenberg([(1, "en")], library, tmp / "raw")  # already on disk: nothing is downloaded
            doc = library.read(library.search("A Book")[0]["id"])
            self.assertEqual(doc["text"], "Once upon a time.")
            self.assertEqual(doc["title"], "A Book (Someone)")
            library.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Reader:
    """Plays the model for the reading prompts."""

    def __init__(self, surprise="NONE", question="How do whales sleep?"):
        self.surprise, self.question, self.seen, self.choices = surprise, question, [], []
        self.pick = None
        self.goal_reply = ("GOAL: Understand how whales sleep without drowning\nWHY: My reading of Moby Dick left "
                           "me wondering\nSEARCH: whale sleep")

    def chat(self, messages, tools=None):
        system = messages[0]["content"]
        if system == KEYWORDS_PROMPT:
            return ModelReply(getattr(self, "words", "WORDS: whale"))
        if system == GOAL_PROMPT:
            self.goal_seen = messages[1]["content"]
            return ModelReply(self.goal_reply)
        if system.startswith(GOAL_DONE_PROMPT.split("{")[0]):
            self.done_seen = system
            return ModelReply(getattr(self, "done_reply", "DONE: 鲸鱼在每一章都继续游着。"))  # M43 S3: from the notes
        if system == CHOOSE_PROMPT:
            self.choices.append(messages[1]["content"])
            lines = [l for l in messages[1]["content"].splitlines() if l[:1].isdigit()]
            if self.pick is not None:
                return ModelReply(f"PICK: {self.pick}")
            whale = next((l.split(".")[0] for l in lines if "Moby" in l), "1")
            return ModelReply(f"PICK: {whale}")
        if system == READ_PROMPT:
            self.seen.append(messages[1]["content"][:80])
            return ModelReply(f"NOTE：<鲸鱼在每一章都继续游着。>\nCONNECTION: 無\n"
                              f"QUESTION: {self.question}\nSURPRISE: {self.surprise}")
        return ModelReply("ok")


class ReadingTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.library.close()
        (self.tmp / "ws").mkdir()
        self.model = Reader()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False,
                               library=self.tmp / "library.db")
        self.clock = Clock()
        drives = self.drives = self.app.drives
        drives.tick_interval = 3600
        drives.clock = self.clock
        drives.rng = random.Random(3)
        drives.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                            awake_since=self.clock.t)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        super().tearDown()

    def away(self, minutes):
        self.clock.t += minutes * 60
        self.drives.update()
        return self.drives.regulate()

    def test_alone_it_reads_keeps_a_note_and_follows_its_question(self):
        self.drives.inner["talk"] = ["tell me about whales"]
        self.assertNotIn("reading", self.drives.regulate())  # the user is here
        self.assertIn("reading", self.away(15))
        entry = self.drives.inner["readings"][-1]
        self.assertIn("Moby Dick", entry["title"])
        notes = [r.text for r in self.app.memory.store.recent(10) if r.text.startswith("我讀了")]
        self.assertEqual(len(notes), 1)
        self.assertIn("第 1 段（共", notes[0])
        self.assertIn("（gutenberg）：鯨魚在每一章都繼續游著。", notes[0])  # Simplified slips are made Traditional
        self.assertNotIn("這讓我想到", notes[0])
        self.assertEqual(self.drives.inner["questions"], ["How do whales sleep?"])
        self.assertEqual(self.app.identity.log.last("read")["data"]["source"], "gutenberg")
        self.assertNotIn("reading", self.away(10))  # not again so soon
        self.assertIn("Lately you read", self.app.identity.prompt())

    def test_the_reader_picks_the_title_that_is_about_the_topic(self):
        self.app.library.library.close()
        writer = Library(self.tmp / "library.db")
        writer.add_many([("kowiki", "ko", "Whale (Unix)", "", "CC BY-SA 4.0", "whale is a shell command. " * 100)])
        writer.close()
        self.app.library.library = Library(self.tmp / "library.db", readonly=True)
        self.drives._topic = lambda: ("what we talked about", "whales")
        self.away(15)
        self.assertIn("Moby Dick", self.drives.inner["readings"][-1]["title"])
        self.assertIn("Whale (Unix)", self.model.choices[-1])
        self.model.pick = "NONE"  # nothing fits: wander instead of reading the wrong thing
        self.drives.inner["questions"] = []
        self.drives._topic = lambda: ("what we talked about", "shell commands for whales")
        count = len(self.drives.inner["readings"])
        for _ in range(12):
            self.away(31)
            if len(self.drives.inner["readings"]) > count:
                break
        self.assertEqual(self.drives.inner["readings"][-1]["why"], "wandering")

    def test_each_concept_and_language_is_searched_and_the_lists_interleave(self):
        # 12-16: four of six goals dropped for "the library had nothing" had their pages there, in Chinese or
        # Korean, behind an English OR-query over several concepts
        self.model.words = "WORDS: memory / 記憶; sleep / 睡眠"
        self.model.pick = "NONE"
        self.assertIsNone(self.drives._find("how memory and sleep go together"))
        offered = self.model.choices[-1]
        self.assertIn("記憶", offered)
        self.assertIn("睡眠", offered)
        self.assertEqual(self.drives._query, "memory sleep")  # the web gets the English words

    def test_the_keyword_line_becomes_separate_searches(self):
        self.assertEqual(search_words("neodymium magnet / 釹磁鐵; moulting / 換羽"),
                         ["neodymium magnet", "釹磁鐵", "moulting", "換羽"])
        self.assertEqual(search_words("Transformer, Self-Attention"), ["Transformer, Self-Attention"])  # old form
        self.assertEqual(search_words("a / A; b；c／d"), ["a", "b", "c", "d"])
        self.assertEqual(len(search_words("; ".join(f"w{i} / 詞{i}" for i in range(9)))), 6)

    def test_readings_grow_into_a_goal_that_is_read_towards_and_closed(self):
        drives, library = self.drives, self.app.library.library
        drives.inner["readings"] = [{"time": 0, "id": 0, "title": "Moby Dick", "part": 1, "note": "A whale.",
                                     "question": "How do whales sleep?"}]
        drives.inner["reading_count"] = 8
        self.away(15)
        goal = drives.reading_goal()
        self.assertEqual(goal["text"], "Understand how whales sleep without drowning")
        self.assertIn("How do whales sleep?", self.model.goal_seen)
        self.assertEqual(self.app.identity.log.last("goal_set")["data"]["kind"], "reading")
        self.assertIn(("my reading goal", "whale sleep（Understand how whales sleep without drowning）"),
                      [(w, t) for w, t in [drives._topic() for _ in range(40)]])
        docs = [library.search(q)[0] for q in ("whale", "homeostasis", "提取資訊", "睡眠")]
        found = iter(docs)
        drives._find = lambda topic: next(found)
        drives._topic = lambda: ("my reading goal", drives.reading_goal()["next"] if drives.reading_goal() else "")
        for _ in range(30):
            self.away(31)
            if drives.reading_goal() is None:
                break
        closed = [g for g in drives.inner["goals"] if g["id"] == goal["id"]][0]
        self.assertEqual(closed["status"], "reached")
        self.assertEqual(len(closed["steps"]), 4)
        self.assertIn("«記憶»", self.model.done_seen)
        self.assertEqual(drives.inner["questions"], [])  # the goal's readings fed the goal, not the question list
        stored = [r.text for r in self.app.memory.store.recent(20) if r.text.startswith("I set myself a goal and reached")]
        self.assertEqual(len(stored), 1)
        self.assertEqual(self.app.identity.log.last("goal_reached")["data"]["steps"], 4)

    def test_a_goal_does_not_follow_an_off_topic_question(self):
        from aether.drives.reading import on_topic
        goal = "理解台藏塔塔身逐層收分並分為三層台階的具體結構功能與文化象徵含義"
        self.assertFalse(on_topic("電場如何具體影響表面扭折的形成數量？", goal))
        self.assertTrue(on_topic("台藏塔的台階象徵什麼？", goal))
        self.assertTrue(on_topic("whale sleep", "Understand how whales sleep without drowning"))
        drives = self.drives
        entry = {"id": 99, "kind": "reading", "text": goal, "why": "", "status": "active", "result": "",
                 "steps": [], "next": "電場如何具體影響表面扭折的形成數量？", "misses": 0}
        drives.inner["goals"].append(entry)
        self.assertIn(("my reading goal", goal), [drives._topic() for _ in range(40)])
        entry["next"] = "台藏塔為何分三層？"
        self.assertIn(("my reading goal", f"台藏塔為何分三層？（{goal}）"), [drives._topic() for _ in range(40)])
        drives._toward_goal(entry, {"title": "台面台階扭折模型"}, "表面物理。", "表面扭折如何形成？")
        self.assertEqual(entry["next"], goal)
        drives._toward_goal(entry, {"title": "台藏塔遺址"}, "塔分三層。", "台藏塔為何分三層台階？")
        self.assertEqual(entry["next"], "台藏塔為何分三層台階？")

    def test_a_goal_about_a_book_being_read_finds_its_part_inside_the_book(self):
        # 12-29: goals 67, 69, 70 asked about Pride and Prejudice while she read it part by part; only a book's
        # opening is indexed and what was read is left out, so each found nothing three times and was dropped
        self.app.library.library.close()
        writer = Library(self.tmp / "library.db")
        filler = "Elizabeth walked to the house and spoke with Jane about the weather. " * 45
        chapters = [filler] * 6
        chapters[3] = filler[:1500] + "On the wedding day Mr. Gardiner was called away, and Darcy stood in for him. " * 20
        writer.add_many([("gutenberg", "en", "Pride and Prejudice (Jane Austen)", "", "Public domain",
                          "\n".join(chapters))])
        book = writer.search("Pride and Prejudice")[0]["id"]
        self.assertEqual(writer.find_in(book, "weather")[:1], [])  # a word on every page points nowhere
        self.assertEqual(writer.find_in(book, "wedding called away"), [])  # no name of the book: not about it
        writer.close()
        self.app.library.library = Library(self.tmp / "library.db", readonly=True)
        drives = self.drives
        drives.inner["readings"].append({"time": self.clock.t, "id": book, "title": "Pride and Prejudice", "lang": "en",
                                         "part": 2, "why": "a book I am reading", "note": "", "question": ""})
        drives.inner["bookmarks"] = {str(book): 3}
        goal = {"id": 70, "kind": "reading", "text": "Why did Darcy stand in at Lydia's wedding for Mr. Gardiner?",
                "why": "", "status": "active", "result": "", "steps": [], "next": "", "misses": 0, "created": 0.0}
        drives.inner["goals"].append(goal)
        self.model.words, self.model.pick = "WORDS: Darcy wedding Gardiner", "NONE"
        drives._topic = lambda: ("my reading goal", goal["text"])
        entry = drives.read_something()
        self.assertEqual((entry["id"], entry["why"]), (book, "my reading goal"))
        part = entry["part"]
        self.assertIn("Darcy stood in", self.app.library.library.read(book, part)["text"])
        self.assertEqual(drives.inner["bookmarks"], {str(book): 3})  # the place in the book is kept
        self.assertEqual((len(goal["steps"]), goal["misses"]), (1, 0))
        self.assertEqual(goal["parts"], [f"{book}:{part}"])
        again = drives.read_something()  # the next reading for it is another part, not the same one again
        self.assertTrue(again is None or again["part"] != part or again["why"] != "my reading goal")

    def test_a_reading_goal_may_build_on_a_goal_reached(self):
        # 12-29: only the other goals were asked BUILDS; ten of the last twelve were reading goals
        drives = self.drives
        drives.inner["goals"].append({"id": 66, "kind": "reading", "text": "Understand how mutexes guard critical sections",
                                      "why": "", "status": "reached", "result": "互斥鎖保護臨界區段。", "steps": []})
        drives.inner["goal_seq"] = 71
        self.model.goal_reply = ("GOAL: Explain how mutexes prevent race conditions\nWHY: My notes on races\n"
                                 "SEARCH: race condition\nBUILDS: goal 66")
        entry = drives.set_reading_goal()
        self.assertEqual(entry["builds_on"], 66)
        self.assertIn("66: Understand how mutexes guard critical sections", self.model.goal_seen)
        self.assertEqual(self.app.identity.log.last("goal_set")["data"]["builds_on"], 66)
        self.model.goal_reply = "GOAL: Learn about owls\nWHY: a bird\nSEARCH: owl\nBUILDS: 12"  # not one reached
        self.assertNotIn("builds_on", drives.set_reading_goal())
        # 12-30: a reached goal named, but nothing in common with it (goal 74 on 72)
        self.model.goal_reply = "GOAL: Learn how owls hunt at night\nWHY: a bird\nSEARCH: owl\nBUILDS: 66"
        self.assertNotIn("builds_on", drives.set_reading_goal())
        from aether.drives.reading import builds_on_topic
        self.assertFalse(builds_on_topic("具體描述手機應用程式透過哪些功能機制鼓勵使用者增加活動量",
                                         "競爭狀態透過 Mutex 類別確保程式碼區塊"))
        self.assertTrue(builds_on_topic("釐清信號量在計數值超過上限時的錯誤代碼", "透過信號量的 P 操作減值"))

    def test_no_goal_when_nothing_pulls(self):
        self.model.goal_reply = "GOAL: NONE"
        self.drives.inner["readings"] = [{"time": 0, "id": 0, "title": "Colmar", "part": 1, "note": "A town."}]
        self.drives.inner["reading_count"] = 8
        self.away(15)
        self.assertIsNone(self.drives.reading_goal())
        self.assertEqual(self.drives.inner["readings_at_goal"], 8)  # asked; not again until eight more

    def test_one_remark_leads_to_one_reading(self):
        self.drives.inner["talk"] = ["tell me about whales"]
        self.drives.rng = random.Random(0)
        self.drives._topic = lambda: ("what we talked about", "tell me about whales")
        self.away(15)
        self.assertEqual(self.drives.inner["talk"], [])
        del self.drives._topic
        self.drives.inner["questions"] = []
        for _ in range(3):
            self.away(31)
        self.assertNotIn("what we talked about", [r.get("why") for r in self.drives.inner["readings"][1:]])

    def test_a_book_is_continued_part_by_part(self):
        self.drives.inner["talk"] = ["whales"]
        self.away(15)
        book = self.drives.inner["readings"][-1]["id"]
        self.assertEqual(self.drives.inner["bookmarks"], {str(book): 2})
        self.drives.inner["questions"] = []
        self.drives.inner["talk"] = []
        for _ in range(12):
            self.away(31)
            if self.drives.inner["readings"][-1]["part"] == 2:
                break
        self.assertEqual(self.drives.inner["readings"][-1]["part"], 2)

    def test_a_book_begun_is_not_dropped_for_the_next_one_met(self):
        self.drives.inner["bookmarks"] = {"999": 7}  # another book, half read
        self.drives.inner["talk"] = ["whales"]
        self.drives._topic = lambda: ("what we talked about", "whales")
        self.away(15)
        self.assertIn("Moby Dick", self.drives.inner["readings"][-1]["title"])
        self.assertEqual(self.drives.inner["bookmarks"], {"999": 7})

    def test_a_wander_goes_somewhere_new(self):
        library = self.app.library.library
        homeostasis = library.search("homeostasis")[0]
        memory = library.search("提取資訊")[0]
        self.drives.inner["readings"] = [{"time": 0, "id": homeostasis["id"], "title": "Homeostasis", "part": 1}]
        draws = iter([homeostasis, memory])
        library.random = lambda *a, **k: next(draws)
        self.drives._topic = lambda: ("wandering", "")
        for _ in range(12):
            self.away(31)
            if len(self.drives.inner["readings"]) > 1:
                break
        self.assertEqual(self.drives.inner["readings"][-1]["title"], "記憶")

    def test_a_surprise_from_reading_waits_for_reflection(self):
        self.model.surprise = "I thought whales stop swimming to sleep."
        self.drives.inner["talk"] = ["whales"]
        self.away(15)
        self.assertEqual(self.drives.inner["unresolved"][-1]["path"], "reading")

    def test_the_drives_may_read_but_the_library_has_nothing_to_write_with(self):
        names = [str(getattr(c, "name", c)) for c in self.app.library.dmz.capabilities]
        self.assertTrue(names)
        self.assertFalse([n for n in names if any(w in n for w in ("Add", "Write", "Delete", "Store"))])
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):  # the component's connection is read-only
            self.app.library.library.conn.execute("delete from docs")
        found = self.app.ui.request("Library.Search", {"query": "記憶"}).wait(10)
        self.assertEqual(found.value[0]["title"], "記憶")



class PoliteFetchTest(unittest.TestCase):
    def test_a_rate_limit_is_waited_out_and_a_missing_page_is_not_retried(self):
        import io
        import urllib.error
        from unittest import mock
        calls, waits = [], []

        def urlopen(request, timeout):
            calls.append(request.full_url)
            if "missing" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
            if len(calls) < 3:
                raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "7"}, None)
            return io.BytesIO(b"ok")

        with mock.patch("urllib.request.urlopen", urlopen):
            self.assertEqual(build._fetch("https://x/a", sleep=waits.append), b"ok")
            self.assertEqual(waits, [7.0, 7.0])
            with self.assertRaises(urllib.error.HTTPError):
                build._fetch("https://x/missing", sleep=waits.append)
        self.assertEqual(len(calls), 4)


if __name__ == "__main__":
    unittest.main()
