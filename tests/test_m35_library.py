"""M35: the video library and the pure helpers of its filler (no network, no ffmpeg)."""

from __future__ import annotations

import importlib.util
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.video.library import VideoLibrary

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("fetch_videos", ROOT / "scripts" / "fetch_videos.py")
fetch_videos = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_videos)


class VideoLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.lib = VideoLibrary(self.tmp / "videos")
        self.src = self.tmp / "in"
        self.src.mkdir()

    def tearDown(self):
        self.lib.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def clip(self, name: str, size: int = 1000, suffix: str = ".mp4") -> Path:
        path = self.src / f"{name}{suffix}"
        path.write_bytes(b"\0" * size)
        return path

    def test_add_get_and_duplicates(self):
        path = self.clip("waves")
        vid = self.lib.add(path, "Ocean waves / at dusk", "Waves on a beach", source="commons", license="CC0",
                           url="https://example.org/waves", duration=59.97)
        self.assertIsInstance(vid, int)
        self.assertTrue(path.exists())  # copied, not moved
        entry = self.lib.get(vid)
        self.assertEqual(entry["title"], "Ocean waves / at dusk")
        self.assertEqual(entry["duration"], 59.97)
        self.assertIsNone(entry["watched"])
        target = Path(entry["path"])
        self.assertTrue(target.is_absolute() and target.is_file())
        self.assertEqual(target.suffix, ".mp4")
        self.assertEqual(target.parent, (self.tmp / "videos").resolve())
        self.assertNotIn("/", target.name.replace(str(target.parent), ""))
        self.assertTrue(self.lib.has_url("https://example.org/waves"))
        self.assertFalse(self.lib.has_url(""))
        self.assertIsNone(self.lib.add(self.clip("again"), "Again", url="https://example.org/waves"))
        self.assertEqual(len(list((self.tmp / "videos").glob("*.mp4"))), 1)
        self.assertIsNone(self.lib.get(9999))

    def test_move_keeps_suffix_and_urlless_clips(self):
        path = self.clip("film", suffix=".WEBM")
        vid = self.lib.add(path, "Film", move=True)
        self.assertFalse(path.exists())
        self.assertTrue(self.lib.get(vid)["path"].endswith(".webm"))
        other = self.lib.add(self.clip("film2"), "Film 2")  # two clips without a URL are fine
        self.assertIsNotNone(other)

    def test_pick_query_and_mark_watched(self):
        a = self.lib.add(self.clip("a"), "Train crossing a bridge", "A steam train", url="u1", duration=30)
        b = self.lib.add(self.clip("b"), "Bees on flowers", "Honey bees in a garden", url="u2", duration=20)
        rng = random.Random(1)
        self.assertEqual(self.lib.pick(rng, query="honey")["id"], b)
        self.assertEqual(self.lib.pick(rng, query="TRAIN")["id"], a)
        self.assertIn(self.lib.pick(rng, query="volcano")["id"], (a, b))  # no match: any unwatched
        self.lib.mark_watched(b, note="bees moving between flowers", labels=["insect", "flower"])
        entry = self.lib.get(b)
        self.assertIsNotNone(entry["watched"])
        self.assertEqual(entry["labels"], ["insect", "flower"])
        self.assertEqual(entry["note"], "bees moving between flowers")
        for _ in range(5):
            self.assertEqual(self.lib.pick(rng, query="bees")["id"], a)  # the watched one is not picked
        self.lib.mark_watched(a)
        self.assertIsNone(self.lib.pick(rng))

    def test_stats(self):
        self.assertEqual(self.lib.stats(), {"videos": 0, "watched": 0, "seconds": 0.0, "bytes": 0, "sources": {}})
        self.lib.add(self.clip("a", 1500), "A", source="commons", url="u1", duration=60)
        b = self.lib.add(self.clip("b", 500), "B", source="nasa", url="u2", duration=12.5)
        self.lib.add(self.clip("c", 100), "C", source="nasa", url="u3", duration=4)
        self.lib.mark_watched(b)
        stats = self.lib.stats()
        self.assertEqual(stats["videos"], 3)
        self.assertEqual(stats["watched"], 1)
        self.assertEqual(stats["seconds"], 76.5)
        self.assertEqual(stats["bytes"], 2100)
        self.assertEqual(stats["sources"], {"commons": 1, "nasa": 2})

    def test_readonly(self):
        vid = self.lib.add(self.clip("a"), "A", url="u1", duration=10)
        ro = VideoLibrary(self.tmp / "videos", readonly=True)
        try:
            self.assertEqual(ro.get(vid)["title"], "A")
            self.assertIsNotNone(ro.pick())
            with self.assertRaises(PermissionError):
                ro.add(self.clip("b"), "B", url="u2")
            ro.mark_watched(vid, note="seen")  # Aether's one write
            self.assertIsNotNone(self.lib.get(vid)["watched"])
        finally:
            ro.close()
        missing = VideoLibrary(self.tmp / "nowhere", readonly=True)
        try:
            self.assertFalse((self.tmp / "nowhere").exists())  # nothing created
            self.assertIsNone(missing.pick())
            self.assertEqual(missing.stats()["videos"], 0)
        finally:
            missing.close()


COMMONS_PAGE = {
    "title": "File:Ocean_surface_waves_09.ogv",
    "videoinfo": [{
        "size": 15442896, "duration": 11.04, "mediatype": "VIDEO",
        "url": "https://upload.wikimedia.org/wikipedia/commons/e/ee/Ocean_surface_waves_09.ogv?utm_source=x",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Ocean_surface_waves_09.ogv",
        "extmetadata": {
            "ImageDescription": {"value": "Wind <b>waves</b> &amp; swell " + "x" * 600},
            "Artist": {"value": "<a href=\"//commons.wikimedia.org/wiki/User:Someone\">Someone</a>"},
            "LicenseShortName": {"value": "CC0"},
        },
        "derivatives": [
            {"src": "https://upload.wikimedia.org/x.ogv", "type": "video/ogg", "width": 1920, "height": 1080},
            {"src": "https://t/240p.webm", "transcodekey": "240p.vp9.webm", "height": 240, "bandwidth": 105472},
            {"src": "https://t/360p.mov", "transcodekey": "360p.mpeg4.mov", "height": 360, "bandwidth": 825592},
            {"src": "https://t/480p.webm", "transcodekey": "480p.vp9.webm", "height": 480, "bandwidth": 677384},
            {"src": "https://t/480p.mov", "transcodekey": "480p.mpeg4.mov", "height": 480, "bandwidth": 999999},
            {"src": "https://t/720p.webm", "transcodekey": "720p.vp9.webm", "height": 720, "bandwidth": 1500000},
        ],
    }],
}

NASA_ASSETS = [
    "http://images-assets.nasa.gov/video/X/X~orig.mp4",
    "http://images-assets.nasa.gov/video/X/X.vtt",
    "http://images-assets.nasa.gov/video/X/X~large.mp4",
    "http://images-assets.nasa.gov/video/X/X~medium.mp4",
    "http://images-assets.nasa.gov/video/X/X~mobile.mp4",
    "http://images-assets.nasa.gov/video/X/X~preview.mp4",
    "http://images-assets.nasa.gov/video/X/X~small.mp4",
    "http://images-assets.nasa.gov/video/X/metadata.json",
    "http://images-assets.nasa.gov/video/X/X~small_1.jpg",
]


class FetcherHelpersTest(unittest.TestCase):
    def test_licence(self):
        ok = fetch_videos.open_licence
        for licence in ("CC0", "CC BY 4.0", "CC BY-SA 3.0", "Public domain", "PD-USGov-NASA"):
            self.assertTrue(ok(licence), licence)
        for licence in ("CC BY-NC 4.0", "CC BY-ND 2.0", "", "GFDL", "Fair use"):
            self.assertFalse(ok(licence), licence)

    def test_clean_title(self):
        self.assertEqual(fetch_videos.clean_title("File:Ocean_surface_waves_09.ogv"), "Ocean surface waves 09")
        self.assertEqual(fetch_videos.clean_title("File:A  dance__in Bali.WEBM"), "A dance in Bali")
        self.assertEqual(fetch_videos.clean_title("File:Version 1.2 demo.mp4"), "Version 1.2 demo")

    def test_choose_derivative(self):
        info = COMMONS_PAGE["videoinfo"][0]
        self.assertEqual(fetch_videos.choose_derivative(info), "https://t/480p.webm")  # 480p, the lighter
        only_360 = dict(info, derivatives=[d for d in info["derivatives"] if d.get("height") in (240, 360)])
        self.assertEqual(fetch_videos.choose_derivative(only_360), "https://t/360p.mov")
        wide = dict(info, derivatives=[dict(info["derivatives"][3], height=200)])  # 480p of a 2.4:1 film
        self.assertEqual(fetch_videos.choose_derivative(wide), "https://t/480p.webm")
        hd = dict(info, derivatives=[info["derivatives"][1], info["derivatives"][-1]])
        self.assertEqual(fetch_videos.choose_derivative(hd), "https://t/720p.webm")  # before 240p or the original
        small = dict(info, derivatives=[info["derivatives"][1]])
        self.assertEqual(fetch_videos.choose_derivative(small), "https://t/240p.webm")
        none = dict(info, derivatives=[])
        original = fetch_videos.choose_derivative(none)
        self.assertEqual(original, "https://upload.wikimedia.org/wikipedia/commons/e/ee/Ocean_surface_waves_09.ogv")
        self.assertTrue(fetch_videos.is_commons_original(original))
        self.assertFalse(fetch_videos.is_commons_original(info["derivatives"][3]["src"].replace(
            "https://t/", "https://upload.wikimedia.org/wikipedia/commons/transcoded/e/ee/X.ogv/")))
        self.assertIsNone(fetch_videos.choose_derivative(dict(none, size=900_000_000)))

    def test_commons_entry(self):
        entry = fetch_videos.commons_entry(COMMONS_PAGE)
        self.assertEqual(entry["fetch"], "https://t/480p.webm")
        self.assertEqual(entry["title"], "Ocean surface waves 09")
        self.assertTrue(entry["description"].startswith("Wind waves & swell"))
        self.assertLessEqual(len(entry["description"]), 400)
        self.assertEqual(entry["license"], "CC0; Someone")
        self.assertEqual(entry["url"], "https://commons.wikimedia.org/wiki/File:Ocean_surface_waves_09.ogv")
        info = COMMONS_PAGE["videoinfo"][0]
        nc = {"title": "File:X.webm", "videoinfo": [dict(info, extmetadata={
            "LicenseShortName": {"value": "CC BY-NC-SA 4.0"}})]}
        self.assertIn("licence", fetch_videos.commons_entry(nc)["skip"])
        short = {"title": "File:X.webm", "videoinfo": [dict(info, duration=2.5)]}
        self.assertIn("2.5 s", fetch_videos.commons_entry(short)["skip"])
        audio = {"title": "File:X.ogg", "videoinfo": [dict(info, mediatype="AUDIO")]}
        self.assertIsNone(fetch_videos.commons_entry(audio))

    def test_nasa_renditions(self):
        links = fetch_videos.nasa_renditions(NASA_ASSETS)
        self.assertEqual([link.rsplit("~", 1)[1] for link in links],
                         ["mobile.mp4", "preview.mp4", "small.mp4", "medium.mp4", "large.mp4", "orig.mp4"])
        self.assertTrue(all(link.startswith("https://") for link in links))
        self.assertEqual(fetch_videos.nasa_renditions([]), [])
        heights = {"mobile": 180, "preview": 270, "small": 360, "medium": 720}
        probed = []

        def probe(url):
            probed.append(url)
            kind = url.rsplit("~", 1)[1].removesuffix(".mp4")
            return {"height": heights.get(kind, 1080), "duration": 133.0, "bit_rate": 1.5e6}

        url, info = fetch_videos.choose_nasa(links, probe)
        self.assertTrue(url.endswith("~small.mp4"))
        self.assertEqual(info["height"], 360)
        self.assertEqual(len(probed), 3)  # stops at the first good enough
        self.assertIsNone(fetch_videos.choose_nasa(links[:2], probe))
        self.assertIsNone(fetch_videos.choose_nasa(links, lambda url: None))

    def test_absurd(self):
        self.assertIsNone(fetch_videos.absurd(60.0, 2e6))
        self.assertIsNone(fetch_videos.absurd(None))
        self.assertIn("whole film", fetch_videos.absurd(70 * 60.0))  # the first minute would be credits
        self.assertIn("s", fetch_videos.absurd(3.0))
        self.assertIn("h", fetch_videos.absurd(30 * 3600.0))
        self.assertIn("Mbit", fetch_videos.absurd(60.0, 200e6))


if __name__ == "__main__":
    unittest.main()
