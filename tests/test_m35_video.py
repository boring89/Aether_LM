"""M35: watching videos: probing, stills, sound, the reflex pass (cuts, motion, a timeline), keyframes,
encoding the lab's frames and clipping a library video."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from aether.perception.video import (CUT_CAP, CUT_FLOOR, VideoKit, cut_threshold, find_cuts, mean_labels,
                                     motion_curve, pick_keyframes, summarise, timeline, tool)


def frame(t, change=None, motion=None, labels=(), faces=0, people=0):
    return {"t": t, "path": f"/x/{t}.jpg", "labels": [{"label": l, "confidence": c} for l, c in labels],
            "change": change, "motion": motion, "faces": faces, "people": people}


class CutsAndTimelineTest(unittest.TestCase):
    def test_threshold_is_relative_but_bounded(self):
        self.assertEqual(cut_threshold([0.1] * 10), CUT_FLOOR)       # 2.5 x 0.1 is below the floor
        self.assertAlmostEqual(cut_threshold([0.2] * 10), 0.5)       # 2.5 x the median
        self.assertEqual(cut_threshold([0.5] * 10), CUT_CAP)         # a busy clip still shows its cuts
        self.assertEqual(cut_threshold([]), CUT_CAP)

    def test_cuts_are_jumps_in_change(self):
        frames = [frame(0)] + [frame(t, change=0.12) for t in range(1, 6)] + [frame(6, change=0.9)] + \
                 [frame(t, change=0.15) for t in range(7, 10)] + [frame(10, change=0.4)]
        self.assertEqual(find_cuts(frames), [6])
        self.assertEqual(find_cuts([frame(0), frame(1, change=0.3), frame(2, change=0.35)]), [])
        self.assertEqual(find_cuts([frame(0)]), [])

    def test_motion_curve_ignores_flow_across_a_cut(self):
        frames = [frame(0), frame(1, 0.1, 0.01), frame(2, 0.9, 0.2), frame(3, 0.1, 0.02)]
        self.assertEqual(motion_curve(frames, [2]), [0.01, 0.01, 0.01, 0.02])
        self.assertEqual(motion_curve([frame(0)]), [0.0])

    def test_mean_labels(self):
        frames = [frame(0, labels=[("dog", 0.8), ("grass", 0.4)]), frame(1, labels=[("dog", 0.6)]), frame(2)]
        labels = mean_labels(frames)
        self.assertEqual(labels[0]["label"], "dog")
        self.assertAlmostEqual(labels[0]["confidence"], 1.4 / 3, places=3)
        self.assertEqual([l["label"] for l in labels], ["dog", "grass"])
        self.assertEqual(mean_labels([]), [])

    def test_timeline_merges_runs(self):
        frames = [frame(0, labels=[("sky", 0.9)]), frame(1, labels=[("sky", 0.7), ("sea", 0.5)]),
                  frame(2), frame(3, labels=[("sea", 0.8)]), frame(4, labels=[("sea", 0.6)]),
                  frame(5, labels=[("sky", 0.5)])]
        runs = timeline(frames)
        self.assertEqual([(r["start"], r["end"], r["label"]) for r in runs],
                         [(0, 3, "sky"), (3, 5, "sea"), (5, 6, "sky")])
        self.assertAlmostEqual(runs[0]["confidence"], 0.8)
        self.assertEqual(timeline([]), [])
        # an unlabelled opening joins the first label
        self.assertEqual(timeline([frame(0), frame(1, labels=[("cat", 0.5)])])[0]["label"], "cat")

    def test_timeline_is_capped(self):
        frames = [frame(t, labels=[("a" if t % 2 else "b", 0.5)]) for t in range(50)]
        runs = timeline(frames, limit=10)
        self.assertEqual(len(runs), 10)
        self.assertEqual(runs[0]["start"], 0)
        self.assertEqual(runs[-1]["end"], 50)
        for a, b in zip(runs, runs[1:]):
            self.assertEqual(a["end"], b["start"])

    def test_summary_and_keyframes(self):
        frames = [frame(0, labels=[("sky", 0.9)], faces=1)]
        frames += [frame(t, change=0.1, motion=0.01, labels=[("sky", 0.9)]) for t in range(1, 8)]
        frames += [frame(8, change=0.95, motion=0.3, labels=[("sea", 0.8)], people=3)]
        frames += [frame(t, change=0.1, motion=0.01, labels=[("sea", 0.8)]) for t in range(9, 20)]
        frames[14]["motion"] = 0.05       # something moves at 14 s
        frames[15]["motion"] = 0.04       # and just after: too close to 14 for a second keyframe
        a = summarise(frames)
        self.assertEqual(a["cuts"], [8])
        self.assertEqual(a["people_max"], 3)
        self.assertEqual(a["faces_max"], 1)
        self.assertEqual(len(a["motion"]), 20)
        self.assertEqual([r["label"] for r in a["timeline"]], ["sky", "sea"])
        keys = pick_keyframes(a, 3)
        self.assertEqual([k["t"] for k in keys], [0, 8, 14])
        keys = pick_keyframes(a, 5)
        times = [k["t"] for k in keys]
        self.assertEqual(len(keys), 5)
        self.assertEqual(times, sorted(times))
        self.assertTrue({0, 8, 14} <= set(times))
        self.assertTrue(all(b - a >= 2 for a, b in zip(times, times[1:])))
        self.assertEqual(len(pick_keyframes(a, 50)), 20)      # past what spacing allows: every frame, once
        self.assertEqual(pick_keyframes({"frames": []}), [])


@unittest.skipUnless(VideoKit.available(), "needs swiftc and ffmpeg (macOS with Homebrew ffmpeg)")
class VideoKitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="aether-m35-"))
        cls.kit = VideoKit(cls.tmp / "bin" / "aether-motion", timeout=300)
        ff = tool("ffmpeg")
        # 0-6 s a busy test pattern; a cut to blue with a yellow square crossing it (6-12 s); 12-16 s still
        # blue; a tone throughout
        cls.video = cls.tmp / "test.mp4"
        subprocess.run([ff, "-y", "-loglevel", "error",
                        "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=6",
                        "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=25:d=6",
                        "-f", "lavfi", "-i", "color=c=yellow:s=120x120:r=25:d=6",
                        "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=25:d=4",
                        "-f", "lavfi", "-i", "sine=f=440:d=16",
                        "-filter_complex", "[1:v][2:v]overlay=x='t*90':y='120+t*10'[b];[0:v][b][3:v]concat=n=3:v=1:a=0[v]",
                        "-map", "[v]", "-map", "4:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        str(cls.video)], check=True, capture_output=True)
        cls.silent = cls.tmp / "silent.mp4"
        subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cls.silent)], check=True, capture_output=True)
        cls.frames = cls.kit.frames(cls.video, cls.tmp / "frames")
        cls.analysis = cls.kit.analyse(cls.frames)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def stream(self, path, kind):
        info = self.kit._probe(path)
        return next(s for s in info["streams"] if s["codec_type"] == kind)

    def test_probe(self):
        info = self.kit.probe(self.video)
        self.assertAlmostEqual(info["duration"], 16, delta=0.1)
        self.assertEqual((info["width"], info["height"]), (640, 360))
        self.assertTrue(info["has_audio"])
        self.assertFalse(self.kit.probe(self.silent)["has_audio"])

    def test_frames_and_their_times(self):
        self.assertEqual(len(self.frames), 16)
        self.assertEqual([f["t"] for f in self.frames], [float(t) for t in range(16)])
        self.assertTrue(all(Path(f["path"]).exists() for f in self.frames))
        out = subprocess.run([tool("ffprobe"), "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                              self.frames[0]["path"]], capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "448,252")

    def test_frames_are_widened_to_the_limit(self):
        few = self.kit.frames(self.video, self.tmp / "few", every=0.5, max_frames=10)
        times = [f["t"] for f in few]
        self.assertLessEqual(len(few), 10)
        self.assertGreaterEqual(len(few), 9)
        self.assertEqual(times[0], 0.0)
        self.assertTrue(all(1.5 <= b - a <= 1.7 for a, b in zip(times, times[1:])), times)

    def test_cut_and_motion(self):
        a = self.analysis
        self.assertEqual(len(a["frames"]), 16)
        self.assertIsNone(a["frames"][0]["change"])
        self.assertTrue(any(5.5 <= t <= 7.0 for t in a["cuts"]), a["cuts"])
        self.assertFalse(any(t >= 13 for t in a["cuts"]), a["cuts"])
        moving = sum(a["motion"][7:12]) / 5
        still = sum(a["motion"][13:16]) / 3
        self.assertGreater(moving, 2 * still, a["motion"])
        self.assertTrue(a["timeline"])
        self.assertEqual(a["timeline"][-1]["end"], 16.0)

    def test_keyframes(self):
        keys = self.kit.keyframes(self.analysis, 4)
        times = [k["t"] for k in keys]
        self.assertLessEqual(len(keys), 4)
        self.assertEqual(times[0], 0.0)
        self.assertTrue(set(self.analysis["cuts"]) & set(times))
        self.assertEqual(times, sorted(times))

    def test_audio(self):
        wav = self.kit.audio(self.video, self.tmp / "sound.wav", seconds=5)
        self.assertIsNotNone(wav)
        a = self.stream(wav, "audio")
        self.assertEqual((a["codec_name"], int(a["sample_rate"]), a["channels"]), ("pcm_s16le", 16000, 1))
        self.assertAlmostEqual(float(a["duration"]), 5, delta=0.1)
        self.assertIsNone(self.kit.audio(self.silent, self.tmp / "none.wav"))
        self.assertFalse((self.tmp / "none.wav").exists())

    def test_encode(self):
        lab = self.tmp / "lab"
        lab.mkdir()
        subprocess.run([tool("ffmpeg"), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=321x241:r=10:d=2", str(lab / "f%03d.png")], check=True, capture_output=True)
        paths = sorted(lab.glob("*.png"))
        self.assertEqual(len(paths), 20)
        out = self.kit.encode(paths, self.tmp / "lab.mp4", fps=10)
        v = self.stream(out, "video")
        self.assertEqual((v["codec_name"], v["pix_fmt"], v["width"], v["height"]), ("h264", "yuv420p", 320, 240))
        self.assertAlmostEqual(self.kit.probe(out)["duration"], 2.0, delta=0.15)

    def test_clip(self):
        source = self.tmp / "source.webm"
        try:
            subprocess.run([tool("ffmpeg"), "-y", "-loglevel", "error", "-i", str(self.video), "-c:v", "libvpx",
                            "-b:v", "500k", "-deadline", "realtime", "-c:a", "libopus", str(source)],
                           check=True, capture_output=True)
        except subprocess.CalledProcessError:
            source = self.video
        kept = self.kit.clip(source, self.tmp / "clip.mp4", seconds=5, height=240)
        self.assertAlmostEqual(kept, 5.0, delta=0.15)
        info = self.kit.probe(self.tmp / "clip.mp4")
        self.assertEqual((info["width"], info["height"]), (426, 240))
        self.assertTrue(info["has_audio"])
        a = self.stream(self.tmp / "clip.mp4", "audio")
        self.assertEqual((a["codec_name"], a["channels"]), ("aac", 1))
        self.assertEqual(self.stream(self.tmp / "clip.mp4", "video")["codec_name"], "h264")
        # a short silent source keeps all it has
        self.assertAlmostEqual(self.kit.clip(self.silent, self.tmp / "short.mp4", seconds=60), 3.0, delta=0.15)



class NeighbouringCutsTest(unittest.TestCase):
    def test_two_frames_running_over_the_line_are_one_cut(self):
        from aether.perception.video import find_cuts
        frames = [{"t": float(t), "change": c} for t, c in enumerate([None, 0.1, 0.1, 0.9, 0.85, 0.1, 0.1, 0.9, 0.1])]
        self.assertEqual(find_cuts(frames), [3.0, 7.0])


if __name__ == "__main__":
    unittest.main()
