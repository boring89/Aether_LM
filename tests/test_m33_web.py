"""M33: arXiv abstracts and the real weather (Open-Meteo) for the garden, through the M32 web component."""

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
from aether.network.gateway import Response
from aether.security import Budgets
from aether.sight.garden import Garden, garden_weather
from aether.web import WebComponent
from test_m28 import Painter
from test_m32_web import Clock, FakeGateway

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.01234v2</id>
    <published>2024-01-03T00:00:00Z</published>
    <title>Exoplanet orbits and
      Kepler's third law</title>
    <summary>  We measure the orbits of 40 exoplanets
      and find they follow Kepler's third law.  </summary>
    <author><name>A. Researcher</name></author>
    <author><name>B. Student</name></author>
  </entry>
</feed>"""


def today(offset=0):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() + offset * 86400))


WEATHER = {"current": {"time": "2026-12-11T22:30", "temperature_2m": 14.2, "weather_code": 61, "precipitation": 0.4,
                       "wind_speed_10m": 12.0, "is_day": 0},
           "daily": {"time": [today(-2), today(-1), today()], "weather_code": [0, 3, 63],
                     "temperature_2m_max": [22.0, 19.5, 16.1], "temperature_2m_min": [15.0, 14.0, 12.3],
                     "precipitation_sum": [0.0, 0.2, 8.5], "wind_speed_10m_max": [10.0, 14.0, 20.0]}}


class MoreGateway(FakeGateway):
    def fetch(self, url, method="GET"):
        host = urlsplit(url).hostname
        if host == "export.arxiv.org":
            self.firewall.check_url(url)
            self.urls.append(url)
            return Response(url, 200, "application/atom+xml", ATOM, False, 10, [], "151.101.1.1")
        if host == "api.open-meteo.com":
            self.firewall.check_url(url)
            self.urls.append(url)
            return Response(url, 200, "application/json", json.dumps(WEATHER), False, 10, [], "1.2.3.4")
        return super().fetch(url, method)


class ArxivAndWeatherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.gateway = MoreGateway()
        self.gateway.firewall.allow_domains += ("export.arxiv.org", "api.open-meteo.com")
        self.web = WebComponent(self.tmp / "log.jsonl", daily=5, gateway=self.gateway, clock=Clock(),
                                place=("Taipei", 25.03, 121.57))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_arxiv_search_and_a_read_that_fetches_nothing_more(self):
        hits = self.web.on_request("Web.Search", {"query": "Kepler third law; exoplanet", "site": "arxiv"})
        self.assertTrue(hits.ok)
        query = parse_qs(urlsplit(self.gateway.urls[-1]).query)["search_query"][0]
        self.assertEqual(query, "all:Kepler AND all:third AND all:law AND all:exoplanet")
        self.assertEqual((hits.value[0]["ref"], hits.value[0]["title"]),
                         ("arxiv:2401.01234v2", "Exoplanet orbits and Kepler's third law"))
        page = self.web.on_request("Web.Read", {"ref": "arxiv:2401.01234v2"})
        self.assertEqual(len(self.gateway.urls), 1)
        self.assertEqual((page.value["source"], page.value["url"]), ("arxiv", "https://arxiv.org/abs/2401.01234v2"))
        self.assertIn("by A. Researcher, B. Student (2024-01-03)", page.value["text"])
        self.assertIn("Abstract: We measure the orbits of 40 exoplanets and find", page.value["text"])

    def test_arxiv_wants_english_words(self):
        self.assertFalse(self.web.on_request("Web.Search", {"query": "克卜勒", "site": "arxiv"}).ok)

    def test_the_weather_of_the_fixed_place(self):
        result = self.web.on_request("Web.Weather", {})
        self.assertTrue(result.ok)
        query = {k: v[0] for k, v in parse_qs(urlsplit(self.gateway.urls[-1]).query).items()}
        self.assertEqual((query["latitude"], query["longitude"]), ("25.03", "121.57"))
        self.assertEqual(result.value["now"]["sky"], "light rain")
        self.assertEqual([d["sky"] for d in result.value["days"]], ["clear", "overcast", "rain"])
        self.assertEqual(result.value["place"], "Taipei")

    def test_no_place_no_weather(self):
        web = WebComponent(self.tmp / "l2.jsonl", gateway=self.gateway)
        self.assertIn("weather", self.web.on_request("Web.Status", None).value["sites"])
        self.assertNotIn("weather", web.on_request("Web.Status", None).value["sites"])
        self.assertFalse(web.on_request("Web.Weather", {}).ok)


class GardenFollowsTheRealDaysTest(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(garden_weather({"code": 0, "temp_min": 10}), "sunny")
        self.assertEqual(garden_weather({"code": 3, "temp_min": 10}), "cloudy")
        self.assertEqual(garden_weather({"code": 3, "temp_min": 10, "precip": 4}), "rain")
        self.assertEqual(garden_weather({"code": 0, "temp_min": -2}), "frost")
        self.assertEqual(garden_weather({"code": 1, "temp_min": 8, "wind": 50}), "dry wind")

    def test_days_with_real_weather_follow_it(self):
        clock = Clock(time.time() - 3 * 86400)
        garden = Garden(None, clock=clock)
        days = [{"date": today(-2), "code": 63, "temp_min": 12, "precip": 9}, {"date": today(-1), "code": 0,
                                                                                 "temp_min": 12}]
        garden.set_real({"name": "Taipei", "lat": 25.03}, days, {"temp": 14.2, "sky": "light rain"})
        seen = {}
        for _ in range(12):
            clock.t += 6 * 3600
            garden.advance()
            if garden.state["steps"] % 4 == 0:
                when = garden.state["started"] + garden.state["steps"] * 6 * 3600
                seen[time.strftime("%Y-%m-%d", time.localtime(when))] = garden.state["weather"]
        self.assertEqual((seen.get(today(-2)), seen.get(today(-1))), ("rain", "sunny"))
        described = garden.describe()
        self.assertEqual((described["place"], described["outside"]["sky"]), ("Taipei", "light rain"))
        self.assertGreater(described["daylight"], 10.0)  # Taipei in December (10.5 h), not 35°N (9.7 h)


class GardenVisitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "ws").mkdir()
        self.model = Painter()
        self.app = Application(self.model, workspace=self.tmp / "ws", data_dir=self.tmp / "data", body=None,
                               vectors=False, budgets=Budgets(()), perception=False, library=False, sight=True,
                               web=True)
        self.gateway = self.app.web.gateway = MoreGateway()
        self.gateway.firewall.allow_domains += ("api.open-meteo.com",)
        self.clock = Clock(time.time())
        d = self.drives = self.app.drives
        d.clock, d.rng = self.clock, random.Random(4)
        d.inner.update(last_user=self.clock.t, curiosity_at=self.clock.t, integrity_at=self.clock.t,
                       awake_since=self.clock.t)
        self.app.start()

    def tearDown(self):
        self.app.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_visit_brings_the_real_weather_at_most_every_six_hours(self):
        prompts = []
        ask = self.drives._ask
        self.drives._ask = lambda prompt, question: prompts.append(prompt) or ask(prompt, question)
        self.drives.tend_garden()
        self.assertEqual(len(self.gateway.urls), 1)
        self.assertIn("Outside, for real, in Taipei: 14.2°C, light rain", prompts[-1])
        self.assertEqual(self.app.garden.garden.state["real"][today()]["sky"], "rain")
        self.clock.t += 3600
        self.drives.tend_garden()
        self.assertEqual(len(self.gateway.urls), 1)
        self.clock.t += 6 * 3600
        self.drives.tend_garden()
        self.assertEqual(len(self.gateway.urls), 2)


if __name__ == "__main__":
    unittest.main()
