"""12-18: hybrid Library search (meaning plus words, reranked on title and lead), with the G16 faked."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from aether.library.hybrid import BACKOFF, Hybrid
from aether.library.store import Library


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class HybridTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.library = Library(self.tmp / "library.db")
        self.library.add_many([
            ("zhwiki", "zh", "台藏塔遺址", "", "CC BY-SA 4.0", "台藏塔遺址位於西安，塔身逐層收分，分為三層台階。" * 20),
            ("zhwiki", "zh", "三層", "", "CC BY-SA 4.0", "三層是一個數字詞。" * 20),
            ("enwiki", "en", "Whale", "", "CC BY-SA 4.0", "Whales are marine mammals. " * 20)])
        self.ids = {d["title"]: d["id"] for d in self.library.leads(range(1, 10))}
        self.calls = []
        self.clock = Clock()

    def tearDown(self):
        self.library.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def hybrid(self, scores=None, fail=False):
        def post(url, body, timeout):
            self.calls.append(url)
            if fail:
                raise OSError("connection refused")
            if url.endswith("/near"):
                return {"near": [[self.ids["三層"], 0.6], [self.ids["台藏塔遺址"], 0.55]]}
            return {"results": [{"index": i, "relevance_score": (scores or {}).get(doc.split("\n")[0], -9.0)}
                                for i, doc in enumerate(body["documents"])]}
        return Hybrid(post=post, clock=self.clock)

    def test_the_page_found_by_meaning_comes_first(self):
        h = self.hybrid({"台藏塔遺址": 1.0, "三層": -0.6})
        hits = h.search(self.library, "台藏塔塔身逐層收分", None, 5)
        self.assertEqual(h.last, "hybrid")
        self.assertEqual([x["title"] for x in hits], ["台藏塔遺址", "三層"])
        self.assertNotIn("lead", hits[0])

    def test_nothing_good_gives_the_plain_search(self):
        h = self.hybrid({})
        self.assertEqual(h.search(self.library, "Whale", None, 5)[0]["title"], "Whale")
        self.assertEqual(h.last, "none good")

    def test_the_language_filter_holds(self):
        h = self.hybrid({"台藏塔遺址": 1.0, "三層": 0.5, "Whale": 0.9})
        self.assertEqual({x["lang"] for x in h.search(self.library, "Whale 台藏塔", "zh", 5)}, {"zh"})

    def test_a_missing_g16_costs_one_try_then_waits(self):
        h = self.hybrid(fail=True)
        self.assertEqual(h.search(self.library, "Whale", None, 5)[0]["title"], "Whale")
        self.assertTrue(h.last.startswith("failed"))
        h.search(self.library, "Whale", None, 5)
        self.assertEqual(len(self.calls), 1)  # backing off: not tried again
        self.clock.now += BACKOFF + 1
        h.search(self.library, "Whale", None, 5)
        self.assertEqual(len(self.calls), 2)

    def test_the_component_uses_it_and_says_how_it_went(self):
        from aether.library.component import LibraryComponent
        component = LibraryComponent(self.tmp / "library.db", hybrid=self.hybrid({"台藏塔遺址": 1.0}))
        component.on_initialize()
        try:
            result = component.on_request("Library.Search", {"query": "台藏塔", "limit": 3})
            self.assertEqual(result.value[0]["title"], "台藏塔遺址")
            import json
            noted = json.loads((self.tmp / "searches.jsonl").read_text().splitlines()[-1])
            self.assertEqual((noted["how"], noted["top"][0]), ("hybrid", "台藏塔遺址"))
        finally:
            component.on_stop()


if __name__ == "__main__":
    unittest.main()
