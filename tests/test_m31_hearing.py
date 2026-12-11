"""M31: hearing and composing: an ABC reader, a synth, listening back, a sound library and its filler."""

from __future__ import annotations

import importlib.util
import math
import random
import shutil
import struct
import tempfile
import time
import unittest
import wave
from pathlib import Path

from aether.hearing.library import SoundLibrary, cosine
from aether.hearing.music import Event, describe, estimate_key, key_signature, note_name, parse, render
from aether.perception.hearing import HearingKit

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("fetch_sounds", ROOT / "scripts" / "fetch_sounds.py")
fetch_sounds = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_sounds)


def pitches(tune):
    return [e.pitches for e in tune.events if e.pitches]


def tone_wav(path: Path, seconds: float, freqs=(440.0,), rate: int = 22050) -> Path:
    """A test WAV without any download: sine tones one after another."""
    frames = bytearray()
    per = seconds / len(freqs)
    for i in range(int(seconds * rate)):
        f = freqs[min(len(freqs) - 1, int(i / rate / per))]
        frames += struct.pack("<h", int(12000 * math.sin(2 * math.pi * f * i / rate)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return path


class AbcTest(unittest.TestCase):
    def test_keys_and_their_signatures(self):
        self.assertEqual(key_signature("C")[0], {})
        self.assertEqual(key_signature("G")[0], {"F": 1})
        self.assertEqual(key_signature("D")[0], {"F": 1, "C": 1})
        self.assertEqual(key_signature("A")[0], {"F": 1, "C": 1, "G": 1})
        self.assertEqual(key_signature("E")[0], {"F": 1, "C": 1, "G": 1, "D": 1})
        self.assertEqual(key_signature("F")[0], {"B": -1})
        self.assertEqual(key_signature("Bb")[0], {"B": -1, "E": -1})
        self.assertEqual(key_signature("Eb")[0], {"B": -1, "E": -1, "A": -1})
        self.assertEqual(key_signature("Am"), ({}, "A minor"))
        self.assertEqual(key_signature("Em")[0], {"F": 1})
        self.assertEqual(key_signature("Dm")[0], {"B": -1})
        self.assertEqual(key_signature("Gm")[0], {"B": -1, "E": -1})
        self.assertEqual(key_signature("D dorian"), ({}, "D dorian"))
        self.assertEqual(key_signature("F#m")[0], {"F": 1, "C": 1, "G": 1})
        self.assertIsNone(key_signature("Q"))

    def test_notes_octaves_and_the_key(self):
        tune = parse("X:1\nT:Scale\nM:4/4\nL:1/4\nK:G\nC D E F | G A B c | c' C, z2 |]")
        self.assertEqual(tune.title, "Scale")
        self.assertEqual(tune.key, "G major")
        notes = [p[0] for p in pitches(tune)]
        self.assertEqual(notes, [60, 62, 64, 66, 67, 69, 71, 72, 84, 48])  # F is sharp in G
        self.assertEqual(tune.skipped, 0)
        self.assertEqual(note_name(60), "C4")
        self.assertEqual(note_name(66), "F#4")

    def test_accidentals_hold_to_the_end_of_the_bar(self):
        tune = parse("L:1/4\nK:C\n^F F =F F | F _B B ^^C |")
        notes = [p[0] for p in pitches(tune)]
        self.assertEqual(notes, [66, 66, 65, 65, 65, 70, 70, 62])
        # in D the key's F# comes back after the bar line, and a natural holds only to it
        tune = parse("L:1/4\nK:D\n=F F | F f |")
        self.assertEqual([p[0] for p in pitches(tune)], [65, 65, 66, 78])

    def test_lengths_rests_and_unit(self):
        tune = parse("M:4/4\nL:1/8\nK:C\nC2 D/2 E/ F// G3/2 z A4 |")
        lengths = [e.length for e in tune.events]
        self.assertEqual(lengths, [1.0, 0.25, 0.25, 0.125, 0.75, 0.5, 2.0])
        self.assertEqual([e.pitches for e in tune.events][5], ())
        starts = [e.start for e in tune.events]
        self.assertEqual(starts[1], 1.0)
        # default unit: 1/8 in 4/4, 1/16 in 2/4 ... and Z rests a whole bar
        self.assertEqual(parse("M:2/4\nK:C\nC D|").events[0].length, 0.25)
        self.assertEqual(parse("M:3/4\nL:1/4\nK:C\nZ2 C|").events[1].start, 6.0)

    def test_chords_broken_rhythm_tuplets_and_ties(self):
        tune = parse("L:1/4\nK:C\n[CEG]2 [c e g] A>B c<d (3CDE F- F |")
        events = tune.events
        self.assertEqual(events[0].pitches, (60, 64, 67))
        self.assertEqual(events[0].length, 2.0)
        self.assertEqual(events[1].pitches, (72, 76, 79))
        self.assertEqual([e.length for e in events[2:6]], [1.5, 0.5, 0.5, 1.5])
        self.assertAlmostEqual(sum(e.length for e in events[6:9]), 2.0, places=5)  # three in the time of two
        self.assertEqual(events[-1].pitches, (65,))
        self.assertEqual(events[-1].length, 2.0)  # F- F is one held F
        self.assertEqual(tune.skipped, 0)

    def test_tempo_and_meter(self):
        tune = parse("M:6/8\nL:1/8\nQ:3/8=60\nK:C\nCDE FGA|")
        self.assertEqual(tune.bar_beats, 3.0)
        self.assertEqual(tune.tempo, 90.0)  # 60 dotted quarters = 90 quarters a minute
        self.assertAlmostEqual(tune.seconds, 2.0)
        self.assertEqual(parse("Q:90\nK:C\nC|").tempo, 90.0)
        self.assertEqual(parse("M:C|\nK:C\nC|").meter, "2/2")

    def test_repeats_are_played_with_their_endings(self):
        tune = parse("L:1/4\nK:C\n|:C D:|E|\n|:F|1 G:|2 A|]")
        self.assertEqual([p[0] for p in pitches(tune)], [60, 62, 60, 62, 64, 65, 67, 65, 69])
        self.assertEqual([e.start for e in tune.events], [0, 1, 2, 3, 4, 5, 6, 7, 8])
        tune = parse("L:1/4\nK:C\nC D :|")  # no |: goes back to the start
        self.assertEqual(len(tune.events), 4)

    def test_junk_is_skipped_and_counted(self):
        tune = parse('X:1\nT:Junk\nK:C\nHello? C D "Am" E !trill! F {g}G @@ & A |\nw: la la la\n% a comment\n')
        self.assertEqual([p[0] for p in pitches(tune)], [60, 62, 64, 65, 67, 69])
        self.assertGreaterEqual(tune.skipped, 2)   # "Hello?" and the stray marks
        self.assertEqual(parse("").events, [])
        self.assertEqual(parse("K:Zzz\nC").skipped, 1)

    def test_caps(self):
        many = parse("L:1/16\nQ:1/4=400\nK:C\n" + "CDEF GABc " * 300)
        self.assertTrue(many.truncated)
        self.assertLessEqual(sum(len(e.pitches) for e in many.events), 1500)
        slow = parse("L:1\nQ:1/4=60\nK:C\n" + "C D E F " * 10)
        self.assertTrue(slow.truncated)
        self.assertLessEqual(slow.seconds, 90.0)


class SynthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_writes_a_wav_of_the_right_length(self):
        tune = parse("M:4/4\nL:1/4\nQ:1/4=120\nK:C\nC E G c | [CEG]4 |]")
        info = render(tune.events, self.tmp / "tune.wav", tune.tempo)
        with wave.open(info["path"]) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 22050))
            seconds = w.getnframes() / w.getframerate()
            frames = w.readframes(w.getnframes())
        self.assertAlmostEqual(seconds, 4.0 + 0.08, delta=0.01)  # 8 beats at 120, plus the release tail
        samples = struct.unpack(f"<{len(frames) // 2}h", frames)
        self.assertGreater(max(samples), 25000)          # normalised
        self.assertLess(max(abs(s) for s in samples), 32767)
        self.assertLess(abs(samples[0]), 50)             # starts softly: no click
        self.assertLess(abs(samples[-1]), 400)           # ends softly

    def test_a_minute_renders_in_a_few_seconds(self):
        abc = "X:1\nM:4/4\nL:1/8\nQ:1/4=120\nK:G\n" + "GABc dBGB|[GBd]2 [Ace]2 [Bdg]4|e2dc BAGF|G2B2 d4|\n" * 8
        tune = parse(abc)
        self.assertAlmostEqual(tune.seconds, 64.0)
        start = time.perf_counter()
        render(tune.events, self.tmp / "long.wav", tune.tempo)
        self.assertLess(time.perf_counter() - start, 5.0)

    def test_render_of_silence(self):
        info = render([Event(0, 2, ())], self.tmp / "rest.wav", 120)
        self.assertAlmostEqual(info["seconds"], 1.08, delta=0.01)


class DescribeTest(unittest.TestCase):
    def test_plain_facts(self):
        abc = ("X:1\nT:Facts\nM:4/4\nL:1/4\nK:D\n"
               "D F A d | D F A d | c B A z | D4 |]")
        tune = parse(abc)
        facts = describe(tune.events, tune.tempo, tune.bar_beats)
        self.assertEqual(facts["notes"], 12)
        self.assertEqual(facts["lowest"], "D4")
        self.assertEqual(facts["highest"], "D5")
        self.assertEqual(facts["key"], "D major")
        self.assertEqual(facts["repeated_bars"], 1)
        self.assertEqual(facts["rests"], 1)
        self.assertEqual(facts["longest_leap"]["semitones"], -12)
        self.assertEqual(facts["longest_leap"]["interval"], "octave")
        self.assertEqual(facts["seconds"], 8.0)
        self.assertIn("D major", facts["summary"])
        self.assertIn("an octave", facts["summary"])
        self.assertIn("rhythm", facts)

    def test_minor_key_contour_and_silence(self):
        tune = parse("L:1/4\nK:Am\nA, C E A | c e a e | c A E C | A,4 |]")
        facts = describe(tune.events, tune.tempo, tune.bar_beats)
        self.assertEqual(facts["key"], "A minor")
        self.assertEqual(facts["contour"], "rises then falls")
        self.assertEqual(estimate_key([]), ("none", 0.0))
        self.assertEqual(describe([])["notes"], 0)


class SoundLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.library = SoundLibrary(self.tmp / "sounds")
        self.src = self.tmp / "a.wav"
        self.src.write_bytes(b"RIFF....")

    def tearDown(self):
        self.library.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_add_pick_mark_and_stats(self):
        def convert(source, target):
            Path(target).write_bytes(b"m4a" * 100)
            return 30.0

        lark = self.library.add(self.src, "Skylark song", "a lark over a meadow", source="commons",
                                license="CC BY-SA 4.0", url="u1", convert=convert)
        cello = self.library.add(self.src, "Cello suite", "solo cello", source="commons", url="u2", convert=convert)
        self.assertIsNone(self.library.add(self.src, "again", url="u1", convert=convert))
        self.assertEqual(self.library.get(lark)["duration"], 30.0)
        self.assertTrue(self.library.get(lark)["path"].endswith(".m4a"))
        self.assertEqual(self.library.pick(random.Random(1), "lark")["id"], lark)
        self.library.mark_heard(lark, {"bird": 0.9, "music": 0.05})
        self.assertEqual(self.library.pick(random.Random(1), "lark")["id"], cello)  # nothing else left
        self.library.mark_heard(cello, {"cello": 0.8, "music": 0.9})
        self.assertIsNone(self.library.pick())
        stats = self.library.stats()
        self.assertEqual((stats["sounds"], stats["heard"], stats["minutes"]), (2, 2, 1.0))
        self.assertEqual(stats["sources"], {"commons": 2})

    def test_novelty(self):
        self.assertEqual(self.library.novelty({"bird": 0.9}), 1.0)  # nothing heard yet
        sid = self.library.add(self.src, "lark", url="u1")
        self.library.mark_heard(sid, {"bird": 0.9, "bird_chirp_tweet": 0.6, "music": 0.05})
        self.assertEqual(self.library.novelty({"bird": 0.88, "bird_chirp_tweet": 0.62, "music": 0.04}), 0.0)
        self.assertEqual(self.library.novelty({"speech": 0.9, "music": 0.1}), 1.0)
        middling = self.library.novelty({"bird": 0.5, "speech": 0.5})
        self.assertTrue(0.0 < middling < 1.0)
        self.assertEqual(self.library.novelty({"bird": 0.9}, exclude=sid), 1.0)
        self.assertEqual(self.library.novelty({}), 0.5)
        self.assertAlmostEqual(cosine({"a": 1.0}, {"a": 2.0}), 1.0)
        self.assertEqual(cosine({"a": 1.0}, {"b": 1.0}), 0.0)


class FetcherTest(unittest.TestCase):
    def test_commons_urls_macos_can_play(self):
        base = "https://upload.wikimedia.org/wikipedia/commons"
        self.assertEqual(fetch_sounds.commons_audio_url(f"{base}/a/ab/Skylark_song.ogg"),
                         f"{base}/transcoded/a/ab/Skylark_song.ogg/Skylark_song.ogg.mp3")
        self.assertEqual(fetch_sounds.commons_audio_url(f"{base}/c/cd/Bach%20suite.oga"),
                         f"{base}/transcoded/c/cd/Bach%20suite.oga/Bach%20suite.oga.mp3")
        self.assertEqual(fetch_sounds.commons_audio_url(f"{base}/1/12/Song.mp3"), f"{base}/1/12/Song.mp3")
        self.assertEqual(fetch_sounds.commons_audio_url(f"{base}/1/12/Song.flac"), f"{base}/1/12/Song.flac")
        self.assertIsNone(fetch_sounds.commons_audio_url(f"{base}/1/12/Tune.mid"))
        self.assertIsNone(fetch_sounds.commons_audio_url(f"{base}/1/12/Clip.webm"))

    def test_licences_and_nasa_assets(self):
        for ok in ("CC BY-SA 4.0", "CC BY 3.0", "Public domain", "CC0", "PD-USGov"):
            self.assertTrue(fetch_sounds.open_licence(ok), ok)
        for bad in ("CC BY-NC 2.0", "CC BY-ND 4.0", "GFDL", "", "All rights reserved"):
            self.assertFalse(fetch_sounds.open_licence(bad), bad)
        assets = ["http://images-assets.nasa.gov/audio/x/x~orig.wav", "http://images-assets.nasa.gov/audio/x/x.mp3",
                  "http://images-assets.nasa.gov/audio/x/x~128k.mp3", "http://images-assets.nasa.gov/audio/x/metadata.json"]
        self.assertEqual(fetch_sounds.nasa_audio_url(assets), "https://images-assets.nasa.gov/audio/x/x~128k.mp3")
        self.assertEqual(fetch_sounds.nasa_audio_url(assets[:1]), "https://images-assets.nasa.gov/audio/x/x~orig.wav")
        self.assertIsNone(fetch_sounds.nasa_audio_url(["a.json", 3]))
        self.assertEqual(fetch_sounds.title_of("File:Skylark_song.ogg"), "Skylark song")
        self.assertEqual(fetch_sounds.suffix_of("https://x/y/Name.ogg.mp3"), ".mp3")
        self.assertIn("User-Agent", fetch_sounds.HEADERS)


@unittest.skipUnless(HearingKit.available() and shutil.which("afconvert"), "needs swiftc and afconvert (macOS)")
class HearingKitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.kit = HearingKit(cls.tmp / "bin" / "aether-hearing", timeout=120)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_info_and_listen_on_a_generated_wav(self):
        wav = tone_wav(self.tmp / "tone.wav", 4.0, (440.0, 660.0))
        info = self.kit.info(wav)
        self.assertEqual((info["sample_rate"], info["channels"]), (22050, 1))
        self.assertAlmostEqual(info["duration"], 4.0, places=2)
        heard = self.kit.listen(wav)
        self.assertAlmostEqual(heard["duration"], 4.0, places=2)
        self.assertTrue(1 <= len(heard["labels"]) <= 6)
        self.assertTrue(heard["timeline"] and len(heard["timeline"]) <= 20)
        self.assertEqual(len(heard["loudness"]), 20)
        self.assertAlmostEqual(heard["peak"], 12000 / 32768, delta=0.02)
        self.assertTrue(all(v > 0.02 for v in heard["vector"].values()))
        self.assertLessEqual(len(heard["vector"]), 48)

    def test_listen_hears_its_own_tune_as_music(self):
        tune = parse("X:1\nL:1/8\nQ:1/4=120\nK:G\n" + "GABc dBGB|[GBd]2 [Ace]2 [Bdg]4|\n" * 3)
        render(tune.events, self.tmp / "tune.wav", tune.tempo)
        labels = [l["label"] for l in self.kit.listen(self.tmp / "tune.wav")["labels"]]
        self.assertTrue({"music", "piano", "keyboard_musical", "synthesizer"} & set(labels), labels)

    def test_cut_and_convert_like_the_fetcher(self):
        long = tone_wav(self.tmp / "long.wav", 40.0, (330.0, 440.0))
        library = SoundLibrary(self.tmp / "sounds")
        filler = fetch_sounds.Filler(library, self.kit, max_mb=10)
        filler.add_file(long, title="long tone", url="file://long")
        aiff = Path("/System/Library/Sounds/Glass.aiff")
        if aiff.exists():
            filler.add_file(aiff, title="Glass", url="file://glass")
        entry = library.get(1)
        self.assertTrue(entry["path"].endswith(".m4a"))
        info = self.kit.info(entry["path"])
        self.assertAlmostEqual(info["duration"], 30.0, delta=0.1)
        self.assertEqual(info["channels"], 1)
        self.assertLess(Path(entry["path"]).stat().st_size, 400_000)
        self.assertEqual(filler.added, 2 if aiff.exists() else 1)
        library.close()

    def test_a_bad_file_is_an_error_not_a_crash(self):
        bad = self.tmp / "bad.wav"
        bad.write_bytes(b"not audio")
        with self.assertRaises(Exception):
            self.kit.listen(bad)


if __name__ == "__main__":
    unittest.main()
