"""On-device video watching through ffmpeg and macOS's Vision framework (M35): what is seen, and when.

ffmpeg (Homebrew's, with libx264 and AAC) does the container work: ``probe`` reads a file's length, size
and whether it has sound; ``frames`` takes one still every second or so; ``audio`` cuts the sound track to
a WAV that ``HearingKit`` can listen to; ``encode`` turns the lab's rendered frames into an MP4; ``clip``
keeps the first minute of any video (WebM, Ogg, MP4...) as a small H.264 + AAC file for the library.

The Swift helper (motion.swift) is compiled on first use with the Command Line Tools' swiftc, exactly as
the vision and hearing helpers are. No model is downloaded: Vision's classifier, feature prints, optical
flow and face and body detectors ship with the OS, and nothing leaves the machine.

``analyse`` is the reflex layer for video, the counterpart of ``VisionKit.look`` and ``HearingKit.listen``:
one pass over the stills gives labels per frame and averaged over the clip, where the cuts are (a jump in
feature-print distance between neighbouring frames), how much moves (optical flow), a timeline of what was
seen when, and the most faces and people in view. ``keyframes`` then picks the few frames worth a closer
look: the opening, the first frame of each new shot and the moments of most movement.

The cut, timeline and keyframe logic are plain functions (``find_cuts``, ``timeline``, ``mean_labels``,
``motion_curve``, ``pick_keyframes``) so they can be tested without the helper.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import threading
from pathlib import Path

from aether.perception.vision import PerceptionError

SOURCE = Path(__file__).with_name("motion.swift")

# A cut is a frame whose feature-print distance to the previous one stands well above the clip's usual
# change: more than CUT_RATIO x the median, but never below CUT_FLOOR (busy synthetic patterns and quick
# pans reach ~0.37 within one shot at one frame a second) and never above CUT_CAP (hard cuts between real
# photographed scenes measured 0.74-1.04, so a clip that changes a lot all the time still shows its cuts).
CUT_RATIO = 2.5
CUT_FLOOR = 0.45
CUT_CAP = 0.7
TIMELINE_MAX = 20
SEARCH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")


def default_binary() -> Path:
    # read from settings without adding to it: DATA_DIR is the one thing it already knows
    from aether.config.settings import DATA_DIR

    return Path(os.environ.get("AETHER_MOTION_BIN", DATA_DIR / "bin" / "aether-motion"))


def tool(name: str) -> str | None:
    """Where an ffmpeg tool is: on PATH, or Homebrew's place (launchd's PATH does not include it)."""
    found = shutil.which(name)
    if found:
        return found
    for folder in SEARCH:
        if (Path(folder) / name).exists():
            return str(Path(folder) / name)
    return None


# ---- the logic over the helper's output, testable on its own ----

def cut_threshold(changes: list[float]) -> float:
    if not changes:
        return CUT_CAP
    return max(CUT_FLOOR, min(CUT_RATIO * statistics.median(changes), CUT_CAP))


def find_cuts(frames: list[dict]) -> list[float]:
    """The times of the frames that open a new shot: ``change`` above ``cut_threshold``."""
    changes = [f["change"] for f in frames if f.get("change") is not None]
    limit = cut_threshold(changes)
    cuts: list[float] = []
    for f in frames:
        if f.get("change") is None or f["change"] <= limit:
            continue
        if cuts and f["t"] - cuts[-1] <= 1.5:  # a jolting hand-held camera crosses the line two frames running
            continue                          # (12-12, Gangtok traffic: 10 and 11 s, 18 and 19 s): one cut
        cuts.append(f["t"])
    return cuts


def motion_curve(frames: list[dict], cuts: list[float] = ()) -> list[float]:
    """One motion value per frame. Flow across a cut compares two different shots and means nothing, so
    a cut frame (and the first frame, which has no previous one) takes its neighbour's value."""
    cut = set(cuts)
    raw = [None if (f.get("motion") is None or f["t"] in cut) else float(f["motion"]) for f in frames]
    out: list[float] = []
    for i, value in enumerate(raw):
        if value is None:
            value = out[-1] if out else next((v for v in raw[i + 1:] if v is not None), 0.0)
        out.append(value)
    return out


def mean_labels(frames: list[dict], top: int = 8) -> list[dict]:
    """Labels averaged over all frames (a frame without a label counts as zero for it)."""
    if not frames:
        return []
    total: dict[str, float] = {}
    for f in frames:
        for l in f.get("labels") or []:
            total[l["label"]] = total.get(l["label"], 0.0) + l["confidence"]
    ranked = sorted(total.items(), key=lambda kv: -kv[1])[:top]
    return [{"label": k, "confidence": round(v / len(frames), 4)} for k, v in ranked]


def timeline(frames: list[dict], limit: int = TIMELINE_MAX) -> list[dict]:
    """The top label per frame, merged while it stays the same: ``[{start, end, label, confidence}]``.
    A frame without labels says nothing and joins the run it falls in. A run ends where the next starts;
    the last ends one frame step after the last frame. Past ``limit`` runs, the shortest are folded into
    their neighbours."""
    if not frames:
        return []
    times = [f["t"] for f in frames]
    steps = [b - a for a, b in zip(times, times[1:]) if b > a]
    step = statistics.median(steps) if steps else 1.0
    runs: list[dict] = []
    for f in frames:
        labels = f.get("labels") or []
        if not labels:
            if runs:
                continue
            label, conf = "", 0.0
        else:
            best = max(labels, key=lambda l: l["confidence"])
            label, conf = best["label"], best["confidence"]
        if runs and (runs[-1]["label"] == label or runs[-1]["label"] == ""):
            run = runs[-1]
            if run["label"] == "" and label:
                run["label"] = label
            run["sum"] += conf
            run["n"] += 1 if label else 0
        else:
            runs.append({"start": f["t"], "label": label, "sum": conf, "n": 1 if label else 0})
    for i, run in enumerate(runs):
        run["end"] = runs[i + 1]["start"] if i + 1 < len(runs) else times[-1] + step
    while len(runs) > max(1, limit):
        i = min(range(len(runs)), key=lambda k: runs[k]["end"] - runs[k]["start"])
        j = i - 1 if i > 0 else i + 1
        a, b = sorted((i, j))
        keep = runs[a] if runs[a]["end"] - runs[a]["start"] >= runs[b]["end"] - runs[b]["start"] else runs[b]
        merged = dict(keep, start=runs[a]["start"], end=runs[b]["end"])
        runs[a:b + 1] = [merged]
    return [{"start": round(r["start"], 3), "end": round(r["end"], 3), "label": r["label"],
             "confidence": round(r["sum"] / r["n"], 4) if r["n"] else 0.0} for r in runs]


def summarise(frames: list[dict]) -> dict:
    """The whole ``analyse`` result from per-frame entries that carry ``t``."""
    cuts = find_cuts(frames)
    return {"frames": frames, "cuts": cuts, "timeline": timeline(frames),
            "motion": [round(m, 6) for m in motion_curve(frames, cuts)], "labels": mean_labels(frames),
            "people_max": max((f.get("people") or 0 for f in frames), default=0),
            "faces_max": max((f.get("faces") or 0 for f in frames), default=0)}


def pick_keyframes(analysis: dict, count: int = 5, gap: float = 2.0) -> list[dict]:
    """The first frame, then the frames that open a new shot (strongest cut first), then the motion peaks
    (strongest first), then whatever lies farthest from what is already picked; no two within ``gap``
    seconds unless there is no other way to reach ``count``. Returned in time order."""
    frames = analysis.get("frames") or []
    if not frames or count <= 0:
        return []
    cuts = set(analysis.get("cuts") or [])
    motion = analysis.get("motion") or motion_curve(frames, list(cuts))
    order = [0]
    order += sorted((i for i, f in enumerate(frames) if f["t"] in cuts),
                    key=lambda i: -(frames[i].get("change") or 0))
    peaks = [i for i in range(1, len(frames)) if frames[i]["t"] not in cuts and motion[i] > 0
             and motion[i] >= motion[i - 1] and (i + 1 == len(frames) or motion[i] >= motion[i + 1])]
    order += sorted(peaks, key=lambda i: -motion[i])

    chosen: list[int] = []

    def far(i: int, limit: float) -> bool:
        return all(abs(frames[i]["t"] - frames[j]["t"]) >= limit for j in chosen)

    for limit in (gap, 0.0):
        for i in order:
            if len(chosen) >= count:
                break
            if i not in chosen and (far(i, limit) if limit else True):
                chosen.append(i)
        # spread out: the frame farthest from everything picked so far
        while len(chosen) < count:
            rest = [i for i in range(len(frames)) if i not in chosen and far(i, limit)]
            if not rest:
                break
            chosen.append(max(rest, key=lambda i: min(abs(frames[i]["t"] - frames[j]["t"]) for j in chosen)))
        if len(chosen) >= count:
            break
    return [frames[i] for i in sorted(chosen)]


# ---- the kit ----

class VideoKit:
    _lock = threading.Lock()

    def __init__(self, binary: Path | None = None, timeout: float = 180.0):
        self.binary = Path(binary or default_binary())
        self.timeout = timeout

    @staticmethod
    def available() -> bool:
        swift = shutil.which("swiftc") is not None or Path("/usr/bin/swiftc").exists()
        return swift and tool("ffmpeg") is not None and tool("ffprobe") is not None

    def ensure(self) -> Path:
        with self._lock:
            if self.binary.exists() and self.binary.stat().st_mtime >= SOURCE.stat().st_mtime:
                return self.binary
            self.binary.parent.mkdir(parents=True, exist_ok=True)
            built = subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(self.binary)],
                                   capture_output=True, text=True, timeout=600)
            if built.returncode != 0:
                raise PerceptionError("BUILD_FAILED", built.stderr.strip()[-500:])
            return self.binary

    def _run(self, *args: str) -> dict:
        try:
            done = subprocess.run([str(self.ensure()), *args], capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise PerceptionError("TIMEOUT", f"watching took longer than {self.timeout:.0f}s") from exc
        if done.returncode != 0:
            raise PerceptionError("MOTION_FAILED", done.stderr.strip()[-300:])
        return json.loads(done.stdout)

    def _ff(self, name: str, *args: str) -> subprocess.CompletedProcess:
        exe = tool(name)
        if exe is None:
            raise PerceptionError("NO_FFMPEG", f"{name} is not installed")
        try:
            done = subprocess.run([exe, *args], capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise PerceptionError("TIMEOUT", f"{name} took longer than {self.timeout:.0f}s") from exc
        if done.returncode != 0:
            raise PerceptionError("FFMPEG_FAILED", done.stderr.strip()[-300:])
        return done

    def _probe(self, path: str | Path) -> dict:
        if not Path(path).exists():
            raise PerceptionError("NOT_FOUND", f"no such file {path}")
        done = self._ff("ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                        str(path))
        return json.loads(done.stdout or "{}")

    def probe(self, path: str | Path) -> dict:
        """``{"duration": s, "width": px, "height": px, "has_audio": bool}`` (as displayed, rotation applied)."""
        info = self._probe(path)
        streams = info.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"
                      and not (s.get("disposition") or {}).get("attached_pic")), None)
        if video is None:
            raise PerceptionError("NO_VIDEO", f"{path} has no video stream")
        duration = 0.0
        for value in ((info.get("format") or {}).get("duration"), video.get("duration")):
            try:
                duration = float(value)
                break
            except (TypeError, ValueError):
                continue
        width, height = int(video.get("width") or 0), int(video.get("height") or 0)
        rotation = 0
        for side in video.get("side_data_list") or []:
            if "rotation" in side:
                rotation = int(float(side["rotation"]))
        if abs(rotation) % 180 == 90:
            width, height = height, width
        return {"duration": duration, "width": width, "height": height,
                "has_audio": any(s.get("codec_type") == "audio" for s in streams)}

    def frames(self, path: str | Path, out_dir: str | Path, every: float = 1.0, max_frames: int = 60,
               side: int = 448) -> list[dict]:
        """One still every ``every`` seconds (widened so there are at most ``max_frames``), the first frame
        at or after each multiple of it, scaled so the longer side is ``side``, as JPEG files in
        ``out_dir``: ``[{"t": seconds from the start, "path"}]``."""
        info = self._probe(path)
        meta = self.probe(path)
        every = max(float(every), 0.04)
        if meta["duration"] > 0 and meta["duration"] / every > max_frames:
            every = meta["duration"] / max_frames
        try:
            start = float((info.get("format") or {}).get("start_time") or 0.0)
        except ValueError:
            start = 0.0
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob("frame-*.jpg"):
            old.unlink()
        e = f"{every:.6f}"
        select = f"select='isnan(prev_selected_t)+gte(floor(t/{e})-floor(prev_selected_t/{e}),1)'"
        scale = f"scale='if(gte(iw,ih),{side},-2)':'if(gte(iw,ih),-2,{side})'"
        done = self._ff("ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "info", "-i", str(path),
                        "-map", "0:v:0", "-vf", f"{select},{scale},showinfo", "-fps_mode", "vfr",
                        "-frames:v", str(int(max_frames)), "-q:v", "3", "-y", str(out / "frame-%04d.jpg"))
        times = [float(m) for m in re.findall(r"Parsed_showinfo.*?pts_time:\s*([-\d.eE+]+)", done.stderr)]
        files = sorted(out.glob("frame-*.jpg"))
        return [{"t": round(max(0.0, t - start), 3), "path": str(p)} for t, p in zip(times, files)]

    def audio(self, path: str | Path, out_wav: str | Path, seconds: float = 60) -> Path | None:
        """The first ``seconds`` of the sound track as mono 16 kHz 16-bit WAV; None without sound."""
        if not self.probe(path)["has_audio"]:
            return None
        self._ff("ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path), "-t",
                 f"{float(seconds):.3f}", "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                 "-y", str(out_wav))
        return Path(out_wav)

    def analyse(self, frames: list[dict]) -> dict:
        """The reflex pass over ``frames`` (as ``frames`` returns them), about 0.1 s a frame once Vision is
        warm: ``frames`` [{t, labels, change, motion, faces, people}]; ``cuts``, the times new shots begin;
        ``timeline``, the top label merged while it stays the same; ``motion``, one value per frame (mean
        optical flow as a fraction of the diagonal, cut frames taking a neighbour's value); ``labels``, the
        top eight averaged over the clip; ``people_max`` and ``faces_max``."""
        if not frames:
            return summarise([])
        seen = self._run("frames", *[str(f["path"]) for f in frames])["frames"]
        if len(seen) != len(frames):
            raise PerceptionError("MOTION_FAILED", f"{len(seen)} results for {len(frames)} frames")
        merged = [{"t": f["t"], "path": str(f["path"]), "labels": s.get("labels") or [], "change": s.get("change"),
                   "motion": s.get("motion"), "faces": s.get("faces") or 0, "people": s.get("people") or 0}
                  for f, s in zip(frames, seen)]
        return summarise(merged)

    def keyframes(self, analysis: dict, count: int = 5) -> list[dict]:
        """At most ``count`` frames worth a closer look, in time order: see ``pick_keyframes``."""
        return pick_keyframes(analysis, count)

    def encode(self, frame_paths: list[str | Path], out_mp4: str | Path, fps: float = 10) -> Path:
        """An H.264 MP4 (yuv420p, even width and height, the first frame's size) from still images."""
        paths = [Path(p).resolve() for p in frame_paths]
        if not paths:
            raise PerceptionError("NO_FRAMES", "nothing to encode")
        with tempfile.TemporaryDirectory() as tmp:
            listing = Path(tmp) / "frames.txt"
            lines = ["ffconcat version 1.0"]
            for p in paths + paths[-1:]:   # the last entry is repeated so its duration counts
                lines += ["file '" + str(p).replace("'", "'\\''") + "'", f"duration {1 / float(fps):.6f}"]
            listing.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            first = self._probe(paths[0])
            stream = (first.get("streams") or [{}])[0]
            w = max(2, int(stream.get("width") or 2) // 2 * 2)
            h = max(2, int(stream.get("height") or 2) // 2 * 2)
            self._ff("ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "concat", "-safe", "0",
                     "-i", str(listing), "-vf", f"scale={w}:{h},setsar=1,format=yuv420p", "-r", f"{float(fps):g}",
                     "-frames:v", str(len(paths)), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                     "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-y", str(out_mp4))
        return Path(out_mp4)

    def clip(self, source: str | Path, out_mp4: str | Path, seconds: float = 60, height: int = 480) -> float:
        """The first ``seconds`` of any video re-encoded to H.264 + AAC 64 kbps mono, at most ``height``
        tall (aspect kept, even width), ``+faststart``; returns the duration kept."""
        self.probe(source)
        self._ff("ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(source), "-t",
                 f"{float(seconds):.3f}", "-map", "0:v:0", "-map", "0:a:0?",
                 "-vf", f"scale=-2:'trunc(min(ih,{int(height)})/2)*2',setsar=1,format=yuv420p",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-movflags", "+faststart", "-y", str(out_mp4))
        return self.probe(out_mp4)["duration"]
