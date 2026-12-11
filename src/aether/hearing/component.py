"""The Hearing component (M31): listening to the sound library, and Aether's own tunes.

- ``Hearing.Pick``: a sound from the library not heard yet.
- ``Hearing.Listen``: Apple's SoundAnalysis on the device (no language model): what kinds of sound, when,
  how loud, and how new it is to Aether. The language model cannot hear; what it knows of a sound is this,
  and the sound's title and description.
- ``Hearing.Compose``: a tune in ABC notation becomes music (``music.render``, a small synthesiser), is kept in
  ``music/`` as ABC, WAV and M4A, and is listened to like any other sound, with plain facts about the tune
  (``music.describe``): its key, range, rhythm, how much it repeats.

Only files inside the library and the music folder can be opened: an id, or a tune's name.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from . import music
from .library import SoundLibrary


class HearingComponent(AbstractComponent):
    name = "Hearing"
    hang_timeout = 300.0

    def __init__(self, library_root: Path, music_dir: Path, kit=None):
        super().__init__()
        self.library_root, self.music = Path(library_root), Path(music_dir)
        self.kit = kit
        self.library: SoundLibrary | None = None
        self._seq = threading.Lock()

    def define(self, dmz):
        dmz.capability("Hearing.Pick", Schema.struct(about=Schema(str, optional=True)),
                       "A sound from Aether's sound library that it has not heard yet", Risk.LOW)
        dmz.capability("Hearing.Listen", Schema.struct(id=Schema(int, optional=True),
                                                       tune=Schema(str, optional=True)),
                       "Listen to a sound (on-device sound analysis, no language model)", Risk.LOW)
        dmz.capability("Hearing.Compose", Schema.struct(abc=str, name=Schema(str, optional=True)),
                       "Turn a tune in ABC notation into music among Aether's tunes, and listen to it", Risk.LOW)
        dmz.capability("Hearing.Stats", None, "What the sound library holds", Risk.LOW)

    def on_initialize(self):
        self.library = SoundLibrary(self.library_root)
        self.music.mkdir(parents=True, exist_ok=True)
        if self.kit is None:
            from ..perception.hearing import HearingKit
            self.kit = HearingKit()

    def on_stop(self):
        if self.library is not None:
            self.library.close()

    def _heard(self, path: Path) -> dict:
        heard = self.kit.listen(path)
        heard.pop("windows", None)
        return heard

    def on_request(self, name, params):
        if name == "Hearing.Pick":
            entry = self.library.pick(query=str(params.get("about") or ""))
            return Result.completed(source=self.name, value=entry) if entry else self.reject("NOT_FOUND", "nothing new")
        if name == "Hearing.Stats":
            return Result.completed(source=self.name, value=self.library.stats())
        if name == "Hearing.Listen":
            if params.get("id") is not None:
                entry = self.library.get(int(params["id"]))
                if entry is None:
                    return self.reject("NOT_FOUND", f"no sound {params['id']}")
                heard = self._heard(Path(entry["path"]))
                vector = heard.pop("vector", {})
                heard["novelty"] = self.library.novelty(vector, exclude=entry["id"])
                self.library.mark_heard(entry["id"], vector)
                return Result.completed(source=self.name, value=heard)
            tune = Path(str(params.get("tune") or "")).name  # a name, never a path
            path = self.music / tune
            if not tune or not path.is_file():
                return self.reject("NOT_FOUND", f"no tune {tune!r}")
            heard = self._heard(path)
            heard.pop("vector", None)
            return Result.completed(source=self.name, value=heard)
        if name == "Hearing.Compose":
            tune = music.parse(str(params["abc"])[:20000])
            if not any(e.pitches for e in tune.events):
                return self.reject("INVALID_TYPE", f"no notes in that ABC ({tune.skipped} parts not understood)")
            stem = "".join(c for c in str(params.get("name") or "") if c.isalnum() or c in "-_")[:40] or "tune"
            base = self.music / f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}"
            with self._seq:
                base.with_suffix(".abc").write_text(str(params["abc"])[:20000], encoding="utf-8")
                made = music.render(tune.events, base.with_suffix(".wav"), tempo=tune.tempo)
                listen_to = base.with_suffix(".wav")
                try:  # a small copy for keeping and for the dashboard; the WAV is only for listening
                    # 64 kbps: AAC refuses 96 kbps for a mono 22 kHz tune, and the tune stayed a WAV (12-11)
                    subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "64000", str(listen_to),
                                    str(base.with_suffix(".m4a"))], capture_output=True, timeout=60, check=True)
                    kept = base.with_suffix(".m4a")
                except (OSError, subprocess.SubprocessError):
                    kept = listen_to
                heard = self._heard(listen_to)
                heard.pop("vector", None)
                if kept != listen_to:
                    listen_to.unlink(missing_ok=True)
            facts = music.describe(tune.events, tempo=tune.tempo, bar_beats=tune.bar_beats)
            return Result.completed(source=self.name, value={
                "tune": kept.name, "title": tune.title, "key": tune.key, "seconds": made["seconds"],
                "skipped": tune.skipped, "truncated": tune.truncated, "facts": facts, "heard": heard})
        return super().on_request(name, params)
