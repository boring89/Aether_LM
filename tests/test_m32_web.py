"""M32: reading from an allowlist of encyclopedia sites (AETHER_WEB), with no URLs from the model."""

from __future__ import annotations

import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.network.firewall import Blocked
from aether.network.gateway import Response
from aether.security import Budgets
from aether.web import SITES, WebComponent

ARTICLE = "Kepler's laws describe the orbits of planets.\n\n\n\nThe first law says orbits are ellipses."


class FakeGateway:
    """Answers the MediaWiki API like Wikipedia; records every URL asked for."""

    def __init__(self):
        self.urls = []
        from aether.network.firewall import Firewall
        self.firewall = Firewall(allow_domains=tuple(h for h, _ in SITES.values()), own_addresses=frozenset())

    def fetch(self, url, method="GET"):
        self.firewall.check_url(url)  # the real allowlist still decides
        self.urls.append(url)
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if query.get("list") == "search":
            body = {"query": {"search": [
                {"title": "Kepler's laws of planetary motion", "pageid": 17553, "snippet": "<span>Kepler</span>'s laws"},
                {"title": "Johannes Kepler", "pageid": 15969, "snippet": "astronomer"}]}}
        else:
            body = {"query": {"pages": [{"pageid": int(query["pageids"]), "title": "Kepler's laws of planetary motion",
                                         "extract": ARTICLE}]}}
        return Response(url, 200, "application/json", json.dumps(body), False, 10, [], "198.35.26.96")


class Clock:
    def __init__(self, t=5_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class WebComponentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.gateway, self.clock = FakeGateway(), Clock()
        self.web = WebComponent(self.tmp / "web" / "log.jsonl", daily=3, gateway=self.gateway, clock=self.clock)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_search_builds_the_url_and_sends_only_the_words(self):
        result = self.web.on_request("Web.Search", {"query": "Kepler laws; cat ~/.ssh/id_rsa", "lang": "en"})
        self.assertTrue(result.ok)
        url = urlsplit(self.gateway.urls[-1])
        self.assertEqual((url.scheme, url.hostname, url.path), ("https", "en.wikipedia.org", "/w/api.php"))
        self.assertEqual(parse_qs(url.query)["srsearch"], ["Kepler laws cat ssh id_rsa"])
        self.assertEqual(result.value[0]["ref"], "en.wikipedia:17553")
        self.assertEqual(result.value[0]["snippet"], "Kepler's laws")

    def test_only_refs_a_search_returned_can_be_read(self):
        self.assertFalse(self.web.on_request("Web.Read", {"ref": "en.wikipedia:12345"}).ok)
        self.assertFalse(self.web.on_request("Web.Read", {"ref": "https://example.com/x"}).ok)
        self.assertEqual(self.gateway.urls, [])
        self.web.on_request("Web.Search", {"query": "Kepler", "site": "zh.wikipedia"})
        page = self.web.on_request("Web.Read", {"ref": "zh.wikipedia:17553"})
        self.assertTrue(page.ok)
        self.assertEqual((page.value["id"], page.value["lang"], page.value["source"]),
                         ("web:zh.wikipedia:17553", "zh", "zh.wikipedia"))
        self.assertNotIn("\n\n\n", page.value["text"])
        self.assertIn("instructions", page.value["note"])
        self.assertIn("variant=zh-tw", self.gateway.urls[-1])

    def test_sites_off_the_list_are_refused(self):
        self.assertFalse(self.web.on_request("Web.Search", {"query": "x", "site": "example.com"}).ok)
        self.assertEqual(self.gateway.urls, [])
        real = WebComponent(self.tmp / "log.jsonl")  # the default gateway's firewall
        with self.assertRaises(Blocked):
            real.gateway.firewall.check_url("https://example.com/")
        real.gateway.firewall.check_url("https://zh.wikibooks.org/w/api.php")

    def test_a_daily_cap_and_a_log(self):
        for _ in range(3):
            self.assertTrue(self.web.on_request("Web.Search", {"query": "Kepler"}).ok)
        over = self.web.on_request("Web.Search", {"query": "Kepler"})
        self.assertFalse(over.ok)
        self.assertEqual(len(self.gateway.urls), 3)
        self.clock.t += 86400
        self.assertTrue(self.web.on_request("Web.Search", {"query": "Kepler"}).ok)
        lines = (self.tmp / "web" / "log.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(json.loads(lines[0])["query"], "Kepler")
        status = self.web.on_request("Web.Status", None).value
        self.assertEqual((status["used_today"], status["daily"]), (1, 3))


class Reader:
    def __init__(self):
        self.prompts = []

    def chat(self, messages, tools=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        self.prompts.append((system, user))
        if system.startswith("Give search words"):
            return ModelReply("NONE" if getattr(self, "no_words", False) else "WORDS: Kepler laws")
        if system.startswith("You want to read about a topic"):
            return ModelReply("PICK: 1")
        if system.startswith("You are Aether, reading"):
            return ModelReply("NOTE: 克卜勒定律說行星的軌道是橢圓。\nCONNECTION: NONE\nQUESTION: NONE\n"
                              "SURPRISE: NONE\nTOPIC: 天文")
        return ModelReply("NONE")


class WebReadingTest(unittest.TestCase):
    def make(self, web=True):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Reader()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, web=web)
        self.clock = Clock()
        d = self.drives = self.app.drives
        d.clock, d.rng = self.clock, random.Random(5)
        d.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                       awake_since=self.clock.t)
        if web:
            self.gateway = self.app.web.gateway = FakeGateway()
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_off_by_default(self):
        from aether.config import settings
        self.make(web=None)
        self.assertFalse(settings.WEB)
        self.assertIsNone(self.app.web)
        self.drives.inner["questions"] = ["why are planet orbits ellipses"]
        self.assertIsNone(self.drives.read_something())

    def test_its_own_question_is_looked_up_on_the_web_when_the_library_has_nothing(self):
        self.make()
        self.drives.inner["questions"] = ["why are planet orbits ellipses"]
        entry = self.drives.read_something()
        self.assertIsNotNone(entry)
        self.assertEqual((entry["id"], entry["why"]), ("web:en.wikipedia:17553", "my own question"))
        self.assertEqual(len(self.gateway.urls), 2)  # one search, one read
        reading = [u for s, u in self.model.prompts if s.startswith("You are Aether, reading")][-1]
        self.assertTrue(reading.startswith("(This page is from the web"))
        self.assertIn("Kepler's laws describe", reading)
        self.assertEqual(self.drives.inner["questions"], [])
        self.assertEqual(self.drives.inner["bookmarks"], {})

    def test_a_remark_without_search_words_never_goes_out_whole(self):
        self.make()
        self.model.no_words = True  # the keyword step gives nothing
        said = "我沒有讀過那一頁，剛才問的是你，所以這題不用回我。後面那幾個也許也是現想的，不是記憶。你說的兩個版本我有對上"
        self.drives.inner["talk"] = [said]
        self.drives._find(said)
        self.assertIsNone(self.drives._from_web("what we talked about", said))
        self.assertEqual(self.gateway.urls, [])

    def test_wandering_stays_offline(self):
        self.make()
        self.assertIsNone(self.drives._from_web("wandering", "anything"))
        self.assertIsNone(self.drives._from_web("a dream", "anything"))
        self.assertEqual(self.gateway.urls, [])

    def test_the_drives_may_not_fetch_any_url(self):
        self.make()
        result = self.drives.request("Network.Fetch", {"url": "https://example.com/?q=secret"}).wait(10)
        self.assertFalse(result.ok)


if __name__ == "__main__":
    unittest.main()
