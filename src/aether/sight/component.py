"""The Sight component (M28): two layers of vision over the image library and Aether's own drawings.

- ``Sight.Pick``: a picture from the library not looked at yet.
- ``Sight.Look``: the reflex layer, Apple's Vision on the device in about 0.3 s, no language model: labels,
  where the eye goes, faces, any text, and how new the picture is to Aether.
- ``Sight.See``: the understanding layer, the language model's vision projector: a glance at the whole
  picture (384 px) and a closer look at up to two regions the reflex layer picked (``boxes``).
- ``Sight.Render``: drawing commands (``@line``, ``@ellipse``, ...; see ``vision.swift``) into a picture
  in ``drawings/``.

Only pictures inside the library and the drawings folder can be opened: an id, or a drawing's name.
"""

from __future__ import annotations

import tempfile
import threading
import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .library import ImageLibrary

BOX = Schema.struct(x=float, y=float, w=float, h=float)

# 12-12: what vision.swift draws, and how many numbers each shape needs before its colour
SHAPES = {"@rect": 4, "@circle": 3, "@ellipse": 4, "@ring": 4, "@line": 5, "@poly": 6}
NAMED = {"white": "ffffff", "black": "000000", "red": "ff0000", "green": "008000", "blue": "0000ff",
         "yellow": "ffff00", "orange": "ffa500", "purple": "800080", "pink": "ffc0cb", "brown": "8b4513",
         "gray": "808080", "grey": "808080", "cyan": "00ffff", "magenta": "ff00ff", "gold": "ffd700",
         "navy": "000080", "silver": "c0c0c0"}


def _hex(token: str) -> str | None:
    """``#rrggbb`` from the colours a model writes: #rgb, #rrggbb, #rrggbbaa, 0x..., or a common name."""
    token = token.strip().strip("`'\";").lower()
    if token in NAMED:
        return "#" + NAMED[token]
    digits = token[2:] if token.startswith("0x") else token.lstrip("#")
    if not digits or any(c not in "0123456789abcdef" for c in digits):
        return None
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    elif len(digits) == 8:
        digits = digits[:6]
    return "#" + digits if len(digits) == 6 else None


def tidy_drawing(text: str) -> tuple[str, int]:
    """Drawing commands as vision.swift reads them, and how many draw something besides the background.

    The renderer splits on single spaces and skips a line it cannot read, so a reply with commas between the
    numbers, a "#fff" or a "white" drew nothing but the background: on 12-12 a whole picture came out black.
    Bullets, backticks, commas, tabs and those colours are mended here; a line still unreadable is dropped.
    """
    lines, drawn = [], 0
    for raw in str(text).splitlines()[:3000]:
        line = raw.strip().lstrip("-*•`>").strip()
        while line[:1].isdigit() and "." in line[:4]:  # "1. @rect ..."
            line = line.split(".", 1)[1].strip()
        line = line.rstrip("`").strip()
        if not line.startswith("@"):
            continue
        parts = line.replace(",", " ").replace("\t", " ").replace("(", " ").replace(")", " ").split()
        head = parts[0].lower()
        if head == "@text":
            if len(parts) >= 6 and _hex(parts[4]):
                lines.append(" ".join([head, *parts[1:4], _hex(parts[4]), *parts[5:]]))
                drawn += 1
            continue
        colour = _hex(parts[-1]) if len(parts) > 1 else None
        numbers = parts[1:-1]
        try:
            [float(n) for n in numbers]
        except ValueError:
            continue
        if colour is None:
            continue
        if head == "@bg":
            lines.append(f"@bg {colour}")
        elif head in SHAPES and len(numbers) >= SHAPES[head]:
            lines.append(" ".join([head, *numbers, colour]))
            drawn += 1
    return "\n".join(lines), drawn


class SightComponent(AbstractComponent):
    name = "Sight"
    hang_timeout = 300.0

    def __init__(self, library_root: Path, drawings: Path, vision=None, eyes=None, keep_from: Path | None = None):
        super().__init__()
        self.library_root, self.drawings = Path(library_root), Path(drawings)
        self.keep_from = Path(keep_from) if keep_from else None  # M34: photos the web component downloaded
        self.vision, self.eyes = vision, eyes  # VisionKit (reflex) and VisionModel (understanding)
        self.library: ImageLibrary | None = None
        self._seq = threading.Lock()

    def define(self, dmz):
        dmz.capability("Sight.Pick", Schema.struct(about=Schema(str, optional=True)),
                       "A picture from Aether's image library that it has not looked at yet", Risk.LOW)
        target = dict(id=Schema(int, optional=True, description="A picture of the library"),
                      drawing=Schema(str, optional=True, description="One of Aether's drawings, by name"))
        dmz.capability("Sight.Look", Schema.struct(**target),
                       "The reflex layer of vision (on-device, no language model)", Risk.LOW)
        dmz.capability("Sight.See", Schema.struct(
            **target, question=Schema(str, optional=True),
            boxes=Schema(list, optional=True, description="Up to two regions to look at closer")),
            "Look at a picture with the language model's eyes", Risk.LOW)
        dmz.capability("Sight.Render", Schema.struct(commands=str, name=Schema(str, optional=True)),
                       "Turn drawing commands into a picture among Aether's drawings", Risk.LOW)
        dmz.capability("Sight.Stats", None, "What the image library holds", Risk.LOW)
        if self.keep_from is not None:
            dmz.capability("Sight.Keep", Schema.struct(
                # 'about', not 'description': that is Schema.struct's own argument
                path=str, title=str, about=Schema(str, optional=True), source=Schema(str, optional=True),
                license=Schema(str, optional=True), url=Schema(str, optional=True)),
                "Take a downloaded photo (only from the web component's folder) into the image library", Risk.LOW)

    def on_initialize(self):
        self.library = ImageLibrary(self.library_root)
        self.drawings.mkdir(parents=True, exist_ok=True)
        if self.vision is None:
            from ..perception.vision import VisionKit
            self.vision = VisionKit()
        if self.eyes is None:
            from ..perception.vlm import VisionModel
            self.eyes = VisionModel(timeout=180.0)

    def on_stop(self):
        if self.library is not None:
            self.library.close()

    def _keep(self, params):
        path = Path(params["path"]).resolve()
        if path.parent != self.keep_from.resolve() or not path.is_file():
            return self.reject("PATH", "only photos the web component downloaded may be kept")
        try:
            new = self.library.add(path, str(params["title"])[:300], str(params.get("about") or "")[:2000],
                                   str(params.get("source") or "")[:60], str(params.get("license") or "")[:200],
                                   str(params.get("url") or "")[:500])
        finally:
            path.unlink(missing_ok=True)
        if new is None:
            return self.reject("DUPLICATE", "that photo is already in the library")
        return Result.completed(source=self.name, value=self.library.get(new))

    def _path(self, params) -> tuple[Path, dict | None]:
        if params.get("id") is not None:
            entry = self.library.get(int(params["id"]))
            if entry is None:
                raise LookupError(f"no picture {params['id']}")
            return Path(entry["path"]), entry
        name = Path(str(params.get("drawing") or "")).name  # a name, never a path
        path = self.drawings / name
        if not name or not path.is_file():
            raise LookupError(f"no drawing {name!r}")
        return path, None

    def on_request(self, name, params):
        if name == "Sight.Pick":
            entry = self.library.pick(query=str(params.get("about") or ""))
            return Result.completed(source=self.name, value=entry) if entry else self.reject("NOT_FOUND", "nothing new")
        if name == "Sight.Keep" and self.keep_from is not None:
            return self._keep(params)
        if name == "Sight.Stats":
            return Result.completed(source=self.name, value=self.library.stats())
        if name == "Sight.Render":
            commands, drawn = tidy_drawing(params["commands"])
            if not drawn:
                return self.reject("INVALID_TYPE", "no shape that can be drawn (lines like '@circle 300 200 50 #ffcc00')")
            stem = "".join(c for c in str(params.get("name") or "") if c.isalnum() or c in "-_")[:40] or "drawing"
            out = self.drawings / f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}.png"
            self.vision.render(commands, out, 600, 400, 14)
            out.with_suffix(".txt").write_text(commands)  # what was drawn, to tell a bad picture from bad commands
            return Result.completed(source=self.name, value={"drawing": out.name, "shapes": drawn})
        try:
            path, entry = self._path(params)
        except LookupError as exc:
            return self.reject("NOT_FOUND", str(exc))
        if name == "Sight.Look":
            seen = self.vision.look(path)
            vector = seen.pop("featureprint", [])
            if entry is not None:
                seen["novelty"] = self.library.novelty(vector, exclude=entry["id"])
                self.library.mark_looked(entry["id"], vector)
            return Result.completed(source=self.name, value=seen)
        if name == "Sight.See":
            if not self.eyes.available():
                return self.reject("UNAVAILABLE", "the model server has no vision projector")
            question = str(params.get("question") or "What do you see? Two sentences.")
            with tempfile.TemporaryDirectory() as tmp:
                whole = self.vision.crop(path, Path(tmp) / "whole.png", max_side=384)
                answer = {"glance": self.eyes.describe(whole, question)}
                closer = []
                for index, box in enumerate((params.get("boxes") or [])[:2]):
                    part = self.vision.crop(path, Path(tmp) / f"part{index}.png",
                                            (box["x"], box["y"], box["w"], box["h"]), max_side=384)
                    closer.append(self.eyes.describe(part, "A closer look at one part of the picture. What is "
                                                           "here? One sentence."))
                answer["closer"] = closer
            return Result.completed(source=self.name, value=answer)
        return super().on_request(name, params)


class GardenComponent(AbstractComponent):
    """The garden (M28): ``Garden.Visit`` runs it up to now and tells how it is; ``Garden.Tend`` does one thing
    to one bed; ``Garden.Drawing`` gives it as drawing commands for ``Sight.Render``."""

    name = "Garden"

    def __init__(self, path: Path, clock=time.time):
        super().__init__()
        self.path, self.clock = Path(path), clock
        self.garden = None

    def define(self, dmz):
        from .garden import ACTIONS, SPECIES
        dmz.capability("Garden.Visit", None, "Go and see the garden: what grew, what died, what needs care", Risk.LOW)
        dmz.capability("Garden.Tend", Schema.struct(
            action=Schema(str, description=" | ".join(ACTIONS)), bed=Schema(int, minimum=0, maximum=23),
            species=Schema(str, optional=True, description="To plant: " + ", ".join(SPECIES))),
            "Do one thing to one bed of the garden", Risk.LOW)
        dmz.capability("Garden.Drawing", None, "The garden as drawing commands", Risk.LOW)
        dmz.capability("Garden.Weather", Schema.struct(place=dict, days=list, now=Schema(dict, optional=True)),
                       "The real weather of a place (from Web.Weather); the garden's days follow it", Risk.LOW)

    def on_initialize(self):
        from .garden import Garden
        self.garden = Garden(self.path, clock=self.clock)

    def on_request(self, name, params):
        if name == "Garden.Visit":
            happened = self.garden.advance()
            self.garden.state["visits"] += 1
            self.garden.save()
            return Result.completed(source=self.name, value={**self.garden.describe(), "since_last_visit": happened})
        if name == "Garden.Tend":
            self.garden.advance()
            try:
                done = self.garden.act(str(params["action"]), int(params["bed"]), str(params.get("species") or ""))
            except ValueError as exc:
                return self.reject("INVALID_TYPE", str(exc))
            return Result.completed(source=self.name, value=done)
        if name == "Garden.Weather":
            self.garden.set_real(params["place"], params["days"], params.get("now"))
            return Result.completed(source=self.name, value=True)
        if name == "Garden.Drawing":
            return Result.completed(source=self.name, value=self.garden.drawing())
        return super().on_request(name, params)
