"""M34: the Stanford Encyclopedia, Wikidata's facts on the knowledge map, and iNaturalist's photos to look at."""

from __future__ import annotations

import json
import random
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from aether.app.application import Application
from aether.components.lm.base import ModelReply
from aether.network.gateway import Gateway, Response
from aether.security import Budgets
from aether.web import sources
from test_m28 import FakeEyes, FakeVision
from test_m32_web import Clock, FakeGateway

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 200

SEARCH = """<html><a href="https://plato.stanford.edu/search/r?entry=/entries/memory/&rank=0&query=memory">
<b>Memory</b></a><div>the <b>memory</b> of things past</div>
<a href="https://plato.stanford.edu/search/r?entry=/entries/memory/&rank=0">https://plato.stanford.edu/entries/memory/</a>
<a href="https://plato.stanford.edu/search/r?entry=/entries/identity-personal/&rank=1">Personal Identity</a>
<div>who we are over time</div></html>"""

ENTRY = """<html><h1>Memory</h1><div id="preamble"><p>Memory is the capacity to keep the past.</p></div>
<div id="toc"><ul><li>1. What memory is</li></ul></div>
<div id="main-text"><h2>1. What memory is</h2><p>Philosophers ask what it is to remember.</p></div>
<div id="bibliography"><p>Aristotle, De Memoria.</p></div></html>"""

ENTITY = {"labels": {"en": {"value": "Johannes Kepler"}, "zh-tw": {"value": "約翰內斯·開普勒"}},
          "descriptions": {"en": {"value": "German astronomer"}},
          "claims": {
              "P1066": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datatype": "wikibase-item",
                                                        "datavalue": {"value": {"id": "Q36620"}}}}],
              "P569": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datatype": "time", "datavalue": {
                  "value": {"time": "+1571-12-27T00:00:00Z", "precision": 11}}}}],
              "P373": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datatype": "string",
                                                       "datavalue": {"value": "Johannes Kepler"}}}],
              "P214": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datatype": "external-id",
                                                       "datavalue": {"value": "12345"}}}]}}
LABELS = {"entities": {"P1066": {"labels": {"zh-tw": {"value": "指導教授"}}},
                       "Q36620": {"labels": {"zh-tw": {"value": "第谷·布拉赫"}}},
                       "P569": {"labels": {"zh-tw": {"value": "出生日期"}}}}}

OBSERVATIONS = {"results": [
    {"id": 7, "observed_on": "2026-12-11", "place_guess": "Daan, Taipei", "description": "by the pond",
     "taxon": {"name": "Gorsachius melanolophus", "preferred_common_name": "Malayan Night Heron"},
     "photos": [{"url": "https://inaturalist-open-data.s3.amazonaws.com/photos/1/square.jpg",
                 "license_code": "cc-by", "attribution": "(c) someone"}]},
    {"id": 8, "taxon": {"name": "Passer montanus"}, "photos": [{"url": "https://x/square.jpg", "license_code": None}]},
]}


class MoreGateway(FakeGateway):
    def fetch(self, url, method="GET", binary=()):
        host = urlsplit(url).hostname
        self.firewall.check_url(url)
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if host == sources.SEP_HOST:
            self.urls.append(url)
            return Response(url, 200, "text/html", SEARCH if "searcher" in url else ENTRY, False, 10)
        if host == sources.WIKIDATA_HOST:
            self.urls.append(url)
            if query.get("action") == "wbsearchentities" and query.get("search") == "Nothing Here":
                body = {"search": []}  # 12-16: many of her concepts have no label to find
            elif query.get("action") == "wbsearchentities":
                body = {"search": [{"id": "Q8963", "label": "Johannes Kepler", "description": "German astronomer"},
                                   {"id": "Q682739", "label": "Johannes Kepler University"}]}
            elif query.get("props") == "labels":
                body = LABELS
            else:
                body = {"entities": {"Q8963": ENTITY}}
            return Response(url, 200, "application/json", json.dumps(body), False, 10)
        if host == sources.INAT_HOST:
            self.urls.append(url)
            return Response(url, 200, "application/json", json.dumps(OBSERVATIONS), False, 10)
        if host in sources.PHOTO_HOSTS:
            self.urls.append(url)
            return Response(url, 200, "image/jpeg", None, False, len(JPEG), data=JPEG if binary else b"")
        return super().fetch(url, method)


def gateway():
    g = MoreGateway()
    g.firewall.allow_domains += (sources.SEP_HOST, sources.WIKIDATA_HOST, sources.INAT_HOST, *sources.PHOTO_HOSTS)
    return g


class ParsingTest(unittest.TestCase):
    def test_sep(self):
        hits = sources.sep_hits(SEARCH)
        self.assertEqual([h["slug"] for h in hits], ["memory", "identity-personal"])
        self.assertEqual(hits[0]["title"], "Memory")
        self.assertIn("memory of things past", hits[0]["snippet"])
        title, text = sources.sep_entry(ENTRY)
        self.assertEqual(title, "Memory")
        self.assertIn("Memory is the capacity", text)
        self.assertIn("Philosophers ask", text)
        self.assertNotIn("1. What memory is\n1. What memory is", text)  # the contents list is left out
        self.assertNotIn("Aristotle", text)

    def test_wikidata(self):
        facts, wanted = sources.wikidata_claims(ENTITY)
        self.assertEqual(wanted, {"P1066", "Q36620", "P569"})  # no Commons category, no identifiers
        text, pairs = sources.wikidata_page(ENTITY, facts, sources.labels_of(LABELS))
        self.assertEqual(pairs, [("指導教授", "第谷·布拉赫"), ("出生日期", "1571-12-27")])
        self.assertTrue(text.startswith("約翰內斯·開普勒 (German astronomer)"))

    def test_inaturalist(self):
        found = sources.inat_observations(OBSERVATIONS)
        self.assertEqual(len(found), 1)  # the one without a licence is left
        self.assertEqual(found[0]["title"], "Malayan Night Heron (Gorsachius melanolophus)")
        self.assertTrue(found[0]["photo"].endswith("/photos/1/medium.jpg"))
        self.assertTrue(sources.is_picture(JPEG))
        self.assertFalse(sources.is_picture(b"<html>"))


class FakeHTTPResponse:
    def __init__(self, content_type, data):
        self.content_type, self.data, self.status = content_type, data, 200
        import email.message
        self.headers = email.message.Message()
        self.headers["Content-Type"] = content_type

    def getheader(self, name, default=None):
        return self.content_type if name == "Content-Type" else default

    def read(self, n):
        chunk, self.data = self.data[:n], self.data[n:]
        return chunk


class GatewayBinaryTest(unittest.TestCase):
    def test_bytes_only_for_the_types_asked_for(self):
        g = Gateway()
        late = time.monotonic() + 10
        got = g._read("u", FakeHTTPResponse("image/jpeg", JPEG), "GET", [], "", late, ("image/jpeg",))
        self.assertEqual((got.data, got.body), (JPEG, None))
        got = g._read("u", FakeHTTPResponse("image/jpeg", JPEG), "GET", [], "", late)
        self.assertEqual((got.data, got.bytes), (b"", 0))
        got = g._read("u", FakeHTTPResponse("application/zip", b"PK"), "GET", [], "", late, ("image/jpeg",))
        self.assertEqual(got.data, b"")


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.prompts = []
        self.app = Application(self, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None, vectors=False,
                               budgets=Budgets(()), perception=False, library=False, sight=True, web=True)
        self.app.sight.vision, self.app.sight.eyes = FakeVision(), FakeEyes()
        self.gateway = self.app.web.gateway = gateway()
        self.clock = Clock(time.time())
        d = self.drives = self.app.drives
        d.clock, d.rng = self.clock, random.Random(3)
        d.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                       awake_since=self.clock.t)
        self.app.start()
        self.app.sight.vision, self.app.sight.eyes = FakeVision(), FakeEyes()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def chat(self, messages, tools=None):  # the model
        system = messages[0]["content"]
        self.prompts.append(system)
        if system.startswith("You are Aether, asleep, sorting") and getattr(self, "map_reply", None):
            return ModelReply(self.map_reply)
        if system.startswith("You are Aether, asleep, sorting"):
            return ModelReply("1: 克卜勒 (Johannes Kepler); 行星軌道\nLINK: 克卜勒 (Johannes Kepler) | 發現 | 行星軌道")
        if system.startswith("You want to read about a topic"):
            return ModelReply("PICK: 1")
        if "image library" in system:
            return ModelReply("我看到一隻夜鷺站在水邊。")
        return ModelReply("NONE")

    def test_a_look_can_be_at_a_real_photo_from_nearby(self):
        self.drives.nature_share = 1.0
        result = self.drives.look_at_something()
        self.assertEqual(result["title"], "Malayan Night Heron (Gorsachius melanolophus)")
        entry = self.app.sight.library.get(result["id"])
        self.assertEqual((entry["source"], entry["license"]), ("inaturalist", "(c) someone [cc-by]"))
        self.assertIn("Daan, Taipei", entry["description"])
        self.assertEqual(list((self.tmp / "data" / "web" / "nature").glob("*")), [])  # moved into the library
        self.drives.inner["last_action"]["look"] = 0
        self.assertNotEqual((self.drives.look_at_something() or {}).get("title"), result["title"])  # not twice

    def test_sight_keeps_only_the_web_folder(self):
        outside = self.tmp / "secret.jpg"
        outside.write_bytes(JPEG)
        kept = self.app.drives.request("Sight.Keep", {"path": str(outside), "title": "x"}).wait(10)
        self.assertFalse(kept.ok)
        self.assertTrue(outside.exists())

    def test_reading_can_go_to_the_stanford_encyclopedia(self):
        self.drives.arxiv_share, self.drives.sep_share = 0.0, 1.0
        self.drives._query = "memory"
        page = self.drives._from_web("my own question", "what is memory")
        self.assertEqual((page["source"], page["title"]), ("sep", "Memory"))

    def test_the_sleep_map_checks_one_concept_on_wikidata(self):
        self.drives.inner["to_map"] = [{"time": self.clock.t, "kind": "read", "title": "Kepler",
                                        "text": "克卜勒發現行星軌道是橢圓"}]
        added = self.drives.map_step()
        self.assertEqual(added["facts"], 1)  # the teacher; the birth date is not a concept
        graph = self.app.knowledge.map.graph(20)
        names = {n["id"]: n["name"] for n in graph["nodes"]}
        self.assertIn(("克卜勒 (Johannes Kepler)", "指導教授", "第谷·布拉赫"),
                      {(names[e["a"]], e["relation"], names[e["b"]]) for e in graph["edges"]})
        search = [u for u in self.gateway.urls if "wbsearchentities" in u][0]
        self.assertEqual(parse_qs(urlsplit(search).query)["search"], ["Johannes Kepler"])
        self.drives.inner["to_map"] = [{"time": self.clock.t, "kind": "read", "title": "Kepler again", "text": "x"}]
        before = len(self.gateway.urls)
        self.drives.map_step()
        self.assertEqual(len(self.gateway.urls), before)  # each concept is looked up once


    def test_when_a_concept_is_not_on_wikidata_the_next_is_tried(self):
        # 12-16: only the first concept was tried, and most had no Chinese label: 0 facts six sleeps running
        self.map_reply = ("1: 後設研究; 無名 (Nothing Here); 克卜勒 (Johannes Kepler)\n"
                          "LINK: 克卜勒 (Johannes Kepler) | 發現 | 後設研究")
        self.drives.inner["to_map"] = [{"time": self.clock.t, "kind": "read", "title": "Kepler", "text": "x"}]
        added = self.drives.map_step()
        self.assertEqual(added["facts"], 1)
        searches = [parse_qs(urlsplit(u).query)["search"][0] for u in self.gateway.urls if "wbsearchentities" in u]
        self.assertEqual(searches, ["Nothing Here", "Johannes Kepler"])  # bracketed English first, then the next

    def test_no_more_than_four_concepts_are_tried_a_step(self):
        self.map_reply = "1: " + "; ".join(f"無名{i} (Nothing Here)" for i in range(6))
        self.drives.inner["to_map"] = [{"time": self.clock.t, "kind": "read", "title": "Empty", "text": "x"}]
        added = self.drives.map_step()
        self.assertEqual(added["facts"], 0)
        self.assertEqual(sum("wbsearchentities" in u for u in self.gateway.urls), 4)


if __name__ == "__main__":
    unittest.main()
