"""Watching (M35): videos from the library and Aether's own lab animations, as capabilities.

``Video.Watch`` is the reflex pass: frames once a second (at most 60), what each shows, how much changed and
moved, where the scene cuts, and the sound track through hearing. It keeps four to six keyframes (the start,
the cuts, the moments of most motion) for ``Video.See``, which shows them to the language model's eyes in one
look, in time order, and asks what happened; if the model cannot take several pictures at once, it looks at
them one by one. ``Video.Animate`` turns a list of drawings into a short film, so an experiment can be
watched moving. Nothing here downloads anything; the library is filled by scripts/fetch_videos.py.
"""

from __future__ import annotations

import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..security import Risk

NAME = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
SEE_PROMPT = ("These are frames from one video, in time order, with the second each was taken at. Say what "
              "happens over time: what is there, what moves or changes, and how it ends. Three or four plain "
              "sentences; describe only what the frames show.")


class VideoComponent(AbstractComponent):
    name = "Video"
    keep_watches = 30

    def __init__(self, library_root: Path, frames_dir: Path, animations_dir: Path, kit=None, vision=None,
                 eyes=None, ears=None):
        super().__init__()
        self.library_root, self.frames_dir = Path(library_root), Path(frames_dir)
        self.animations_dir = Path(animations_dir)
        self.kit, self.vision, self.eyes, self.ears = kit, vision, eyes, ears
        self.library = None
        self.watched: dict[str, dict] = {}   # key -> the last reflex pass, with its keyframes
        self._lock = threading.Lock()

    def define(self, dmz):
        target = dict(id=Schema(int, optional=True, description="A video of the library"),
                      animation=Schema(str, optional=True, description="One of Aether's animations, by name"))
        dmz.capability("Video.Pick", Schema.struct(about=Schema(str, optional=True)),
                       "A video from the library that Aether has not watched yet", Risk.LOW)
        dmz.capability("Video.Watch", Schema.struct(**target),
                       "Watch a video with the reflexes: frames, motion, cuts and sound (no language model)", Risk.LOW)
        dmz.capability("Video.See", Schema.struct(**target),
                       "Look at a watched video's keyframes with the language model's eyes", Risk.LOW)
        dmz.capability("Video.Done", Schema.struct(id=int, note=Schema(str, optional=True),
                                                   labels=Schema(list, optional=True)),
                       "Mark a library video as watched, with what Aether made of it", Risk.LOW)
        dmz.capability("Video.Animate", Schema.struct(frames=list, name=str, fps=Schema(int, optional=True,
                                                                                        minimum=2, maximum=30)),
                       "Turn drawings (one per frame) into a short film among Aether's animations", Risk.LOW)
        dmz.capability("Video.Stats", None, "What the video library holds", Risk.LOW)

    def on_initialize(self):
        from .library import VideoLibrary
        self.library = VideoLibrary(self.library_root)
        for folder in (self.frames_dir, self.animations_dir):
            folder.mkdir(parents=True, exist_ok=True)
        if self.kit is None:
            from ..perception.video import VideoKit
            self.kit = VideoKit()
        if self.vision is None:
            from ..perception.vision import VisionKit
            self.vision = VisionKit()
        if self.eyes is None:
            from ..perception.vlm import VisionModel
            self.eyes = VisionModel(timeout=300.0)

    def on_stop(self):
        if self.library is not None:
            self.library.close()

    # ------------------------------------------------------------------ helpers

    def _target(self, params) -> tuple[str, Path, dict]:
        if params.get("id") is not None:
            entry = self.library.get(int(params["id"]))
            if entry is None:
                raise LookupError(f"no video {params['id']}")
            return f"v{entry['id']}", Path(entry["path"]), entry
        name = str(params.get("animation") or "")
        if not NAME.match(name):
            raise LookupError("give a library id or an animation name")
        path = self.animations_dir / f"{name}.mp4"
        if not path.exists():
            raise LookupError(f"no animation {name}")
        return f"a-{name}", path, {"title": name, "source": "lab", "description": "", "animation": name}

    def _tidy(self) -> None:
        folders = sorted((p for p in self.frames_dir.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
        for old in folders[:-self.keep_watches]:
            shutil.rmtree(old, ignore_errors=True)
            self.watched.pop(old.name, None)

    # ------------------------------------------------------------------ capabilities

    def on_request(self, name, params):
        params = params or {}
        if name == "Video.Pick":
            entry = self.library.pick(query=str(params.get("about") or ""))
            return Result.completed(source=self.name, value=entry) if entry else self.reject("NOT_FOUND", "nothing new")
        if name == "Video.Stats":
            return Result.completed(source=self.name, value={**self.library.stats(),
                                                             "animations": len(list(self.animations_dir.glob("*.mp4")))})
        if name == "Video.Done":
            self.library.mark_watched(int(params["id"]), str(params.get("note") or "")[:600],
                                      [str(x)[:40] for x in (params.get("labels") or [])][:8])
            return Result.completed(source=self.name, value=True)
        if name == "Video.Animate":
            return self._animate(params)
        try:
            key, path, entry = self._target(params)
        except LookupError as exc:
            return self.reject("NOT_FOUND", str(exc))
        if name == "Video.Watch":
            return self._watch(key, path, entry)
        if name == "Video.See":
            return self._see(key)
        return super().on_request(name, params)

    def _watch(self, key: str, path: Path, entry: dict):
        with self._lock:
            folder = self.frames_dir / key
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(parents=True)
            try:
                info = self.kit.probe(path)
                frames = self.kit.frames(path, folder, every=0.5 if key.startswith("a-") else 1.0)  # films are short
                if not frames:
                    return self.reject("EMPTY", "no frames could be read")
                seen = self.kit.analyse(frames)
                keys = self.kit.keyframes(seen, 5)
            except Exception as exc:  # noqa: BLE001 - a broken file or helper: say so, do not hang
                shutil.rmtree(folder, ignore_errors=True)
                return self.reject("FAILED", f"{type(exc).__name__}: {exc}"[:300])
            keep = {Path(k["path"]).name for k in keys}
            for frame in frames:  # only the keyframes stay, for Video.See and the dashboard
                if Path(frame["path"]).name not in keep:
                    Path(frame["path"]).unlink(missing_ok=True)
            heard = None
            ears = self.ears() if callable(self.ears) and not hasattr(self.ears, "listen") else self.ears
            if info.get("has_audio") and ears is not None:
                wav = folder / "sound.wav"
                try:
                    if self.kit.audio(path, wav):
                        heard = ears.listen(wav)
                except Exception:  # noqa: BLE001 - seeing does not need hearing
                    heard = None
                wav.unlink(missing_ok=True)
            value = {"key": key, "title": entry.get("title", ""), "description": entry.get("description", ""),
                     "source": entry.get("source", ""), "id": entry.get("id"), "animation": entry.get("animation"),
                     "duration": info.get("duration"), "labels": seen.get("labels", [])[:6],
                     "timeline": seen.get("timeline", [])[:20], "cuts": seen.get("cuts", [])[:20],
                     "motion": [round(m or 0.0, 4) for m in seen.get("motion", [])],
                     "people": seen.get("people_max", 0), "faces": seen.get("faces_max", 0),
                     "keyframes": [{"t": k["t"], "file": f"{key}/{Path(k['path']).name}"} for k in keys],
                     "heard": ({"labels": (heard.get("labels") or [])[:5], "timeline": (heard.get("timeline") or [])[:8]}
                               if heard else None)}
            self.watched[key] = {**value, "paths": [k["path"] for k in keys]}
            self._tidy()
        return Result.completed(source=self.name, value=value)

    def _see(self, key: str):
        watched = self.watched.get(key)
        if not watched:
            return self.reject("NOT_WATCHED", "watch it first (Video.Watch)")
        if not self.eyes.available():
            return self.reject("UNAVAILABLE", "the eyes (vision model) are not there now")
        paths, times = watched["paths"], [k["t"] for k in watched["keyframes"]]
        labels = [f"Frame {i + 1}, at {t:.0f} s:" for i, t in enumerate(times)]
        try:
            text, mode = self.eyes.describe_many(paths, SEE_PROMPT, labels), "together"
        except Exception:  # noqa: BLE001 - one picture at a time, then
            parts = []
            for label, path in zip(labels, paths):
                try:
                    parts.append(f"{label} {self.eyes.describe(path, 'What is in this frame? One sentence.')}")
                except Exception:  # noqa: BLE001
                    continue
            if not parts:
                return self.reject("FAILED", "the eyes could not see the frames")
            text, mode = "\n".join(parts), "one by one"
        return Result.completed(source=self.name, value={"seen": text.strip()[:1500], "frames": len(paths),
                                                         "mode": mode})

    def _animate(self, params):
        name = str(params["name"])
        if not NAME.match(name):
            return self.reject("INVALID_TYPE", "a name of letters, digits, - and _")
        drawings = [str(d) for d in params["frames"]][:300]
        if not drawings:
            return self.reject("EMPTY", "no frames")
        with self._lock, tempfile.TemporaryDirectory() as tmp:
            paths = []
            try:
                for i, commands in enumerate(drawings):
                    commands = "\n".join(l for l in commands.splitlines()[:3000] if l.startswith("@"))
                    paths.append(self.vision.render(commands, Path(tmp) / f"f{i:04d}.png", 600, 400))
                out = self.kit.encode(paths, self.animations_dir / f"{name}.mp4", int(params.get("fps") or 10))
            except Exception as exc:  # noqa: BLE001
                return self.reject("FAILED", f"{type(exc).__name__}: {exc}"[:300])
        return Result.completed(source=self.name, value={"animation": name, "file": Path(out).name,
                                                         "frames": len(paths), "time": time.time()})
