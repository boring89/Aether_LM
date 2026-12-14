"""The eyes (M40, 12-13): one frame in, numbered things out, for any screen.

``Eyes.see`` runs the helper once (eyes.swift ``parse``: edges, flat regions, rules, OCR words, icon hashes and
prints), builds the scene (scene.py), names what her vocabulary knows, and hands back M39's OCR lines unchanged
beside it, so everything that read lines still does. ``diff`` is the cheap verb for settle polls;
``flush_names`` is the one place her sight is asked about an icon, a few times a day.

The helper is compiled in a background thread when the daemon attaches the eyes (``start``): until it is
ready the desk reads the screen with M39's reader, and a failed build turns the eyes off for the life of the
process.
"""

from __future__ import annotations

import itertools
import logging
import threading

from ..vision import PerceptionError
from .kit import VERSION, EyesKit
from .render import render
from .scene import Element, Scene, build_scene
from .vocab import SAME, Vocabulary, plain, verdict

log = logging.getLogger(__name__)

PICTURED = ("icon", "object")
MAX_WANTED = 32


def pictured(e: Element) -> bool:
    """A thing known only by its picture: an icon, an object, a button with no text."""
    return bool(e.dh) and (e.kind in PICTURED or (e.kind == "button" and not e.text))


class Eyes:
    def __init__(self, kit: EyesKit | None = None, vocab: Vocabulary | None = None, namer=None,
                 per_day: int = 12):
        self.kit = kit or EyesKit()
        self.vocab = vocab or Vocabulary(None)
        self.namer = namer
        self.per_day = per_day
        self.dead: str | None = None          # why the build failed, for good
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._ids = itertools.count(1)
        # dh -> (png, box, fp, sd, kind, print box, shape, spot): worth asking about
        self._wanted: dict[str, tuple] = {}
        self.seer = None                      # M41: the seer's hints (seer.py), attached by the daemon when on

    # --- the helper ---

    def start(self) -> None:
        """Compile the helper off the caller's thread (the desk's open must not wait up to 10 minutes)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._build, name="eyes-build", daemon=True)
            self._thread.start()

    def _build(self) -> None:
        try:
            self.kit.ensure()
            self._ready.set()
        except PerceptionError as exc:
            self.dead = f"{exc.code}: {exc}" if hasattr(exc, "code") else str(exc)
            log.warning("the eyes are off for this run: %s", self.dead)
        except Exception as exc:  # noqa: BLE001 - a build that cannot start is a failed build
            self.dead = f"BUILD_FAILED: {exc}"
            log.warning("the eyes are off for this run: %s", self.dead)

    def ready(self) -> bool:
        """Built, and still up to date. 12-13 (review): a newer eyes.swift merged into the live checkout mid-run
        makes them step aside (M39's reader) until a restart builds it in the background; never a compile on the
        action path, never a new helper's output read by the old Python."""
        if self.dead:
            return False
        if not self._ready.is_set():
            if self._thread is None and self.kit.ready():
                self._ready.set()
            return self._ready.is_set()
        return self.kit.ready()

    @staticmethod
    def _versioned(raw: dict) -> dict:
        if raw.get("v") != VERSION:
            raise PerceptionError("VERSION", f"the eyes' helper speaks version {raw.get('v')!r}, not {VERSION}")
        return raw

    # --- seeing ---

    def see(self, png: bytes, width: int, height: int, focus: str = "", prev: bytes | None = None):
        """(lines, scene, raw) for one capture: the M39 reader's lines, the scene, the helper's measurements."""
        if self.dead:
            raise PerceptionError("BUILD_FAILED", self.dead)
        raw = self._versioned(self.kit.parse(png, prev, skip=tuple(self.vocab.known_dhashes())))
        scene = build_scene(raw, focus, self.vocab, scene_id=next(self._ids), frame=None)
        for e in scene.elements:
            if not pictured(e):
                continue
            sd = e.extra.get("sd", 99)
            self.vocab.saw(e.dh, sd)
            if e.name:
                self._wanted.pop(e.dh, None)   # named meanwhile (another hash of the same picture): not asked
            elif len(self._wanted) < MAX_WANTED and self.vocab.worth_asking(e.dh, sd):
                self._wanted[e.dh] = (png, e.box, e.fp, sd, e.kind, e.extra.get("pbox") or e.box,
                                      e.extra.get("shape", ""), e.extra.get("spot"))
            if self.seer is not None and not e.name:
                self._seer_look(e, png, sd)
        self.vocab.save()
        return scene.lines, scene, raw

    def _seer_look(self, e: Element, png: bytes, sd: float) -> None:
        """M41: what the seer said a nameless picture looks like (a hint, ``e.extra["seer"]``), or, for a new one,
        a place in its queue: not plain, not a picture that stood beside different labels, and none her vocabulary
        has a word or a guess for by its hash. Memory only: the seer's thread does the asking."""
        if plain(e.dh, sd):
            return
        shape = e.extra.get("shape", "")
        try:
            hint = self.seer.hint(e.dh, e.fp, sd, shape)
            if hint:
                e.extra["seer"] = hint
            elif not self.vocab.knows(e.dh, sd) and not self.vocab.is_mixed(e.dh, e.fp, sd):
                self.seer.offer(e.dh, png, e.extra.get("pbox") or e.box, e.fp, sd, shape)
        except Exception as exc:  # noqa: BLE001 - a hint is a nicety; the view never fails for it
            log.info("the seer's hints failed: %s", exc)

    def view(self, scene: Scene) -> str:
        return render(scene)

    def diff(self, before: bytes, after: bytes) -> dict:
        return self._versioned(self.kit.diff(before, after)).get("diff") or {}

    # --- names ---

    def _print(self, png: bytes | None, box, fp: str | None) -> str | None:
        """A picture's print: the parse's, else one asked for now (12-13, review: the parse prints at most 16 a
        frame, and a word kept with no print could never be recognised again)."""
        if fp or png is None or not box:
            return fp
        try:
            return self.kit.print_box(png, box).get("fp") or None
        except Exception as exc:  # noqa: BLE001 - then no word is kept
            log.info("no print for a picture: %s", exc)
            return None

    def name(self, element: Element, word: str, png: bytes | None = None) -> bool:
        """Her own word for a thing (``NAME #n word``); ``png`` is the frame it was shown on."""
        fp = self._print(png, element.extra.get("pbox") or element.box, element.fp)
        done = self.vocab.learn(word, element.dh, fp, "told", element.kind, element.extra.get("sd", 99),
                                shape=element.extra.get("shape", ""), spot=element.extra.get("spot"))
        self.vocab.save()
        return done

    def learn_effect(self, element: Element, effect: str | None, png: bytes | None = None) -> None:
        if effect and pictured(element) and not element.name:
            fp = self._print(png, element.extra.get("pbox") or element.box, element.fp)
            sd, shape, spot = element.extra.get("sd", 99), element.extra.get("shape", ""), element.extra.get("spot")
            self.vocab.learn_effect(element.dh, fp, effect, element.kind, sd, shape=shape, spot=spot)
            # M41: the seer's hint is a word only when what her own click did agrees with it (round 3's rule)
            hint = element.extra.get("seer")
            if hint and verdict(hint, effect) == "agree" and \
                    self.vocab.learn_hint(hint, element.dh, fp, element.kind, sd, shape=shape, spot=spot):
                if self.seer is not None:
                    self.seer.note_promoted()
            self.vocab.save()

    def new_session(self) -> None:
        self.vocab.new_session()

    def flush_names(self, limit: int = 1) -> int:
        """Ask her sight about up to ``limit`` icons seen in two sessions and never asked (or not for 7 days), within
        the day's budget. Called only by the desk's open, and only when the drive says she is alone (12-13: a
        2-30 s call must not run while the user arrives)."""
        if self.namer is None or not self._wanted or self.dead:
            return 0
        named = tries = 0
        for dh in list(self._wanted):
            if tries >= limit:
                break
            entry = self._wanted.pop(dh)
            png, box, fp, sd, kind, pbox, *rest = entry
            shape, spot = (list(rest) + ["", None])[:2]
            if not self.vocab.worth_asking(dh, sd) or plain(dh, sd):
                continue
            # 12-13 (review): the same picture queued under another hash (a selected row, an unfocused bar) and
            # named since by its print is not paid for twice
            known = self.vocab.find(dh, fp, sd)
            if known is not None and known[1] <= SAME and self.vocab.covers(known[0], dh, shape, spot, sd):
                continue
            if not self.namer.available() or self.vocab.left(self.per_day) <= 0:
                self._wanted[dh] = entry
                break
            fp = self._print(png, pbox, fp)
            if not fp:
                continue   # a name it could never be known by again is not worth a call
            self.vocab.spend(self.per_day)
            tries += 1
            try:
                word = self.namer.name(self.kit.crop(png, box))
            except Exception as exc:  # noqa: BLE001 - asked and failed: not again today
                log.info("naming an icon failed: %s", exc)
                word = None
            self.vocab.mark_asked(dh, ok=word is not None)
            if word:
                # 12-14 (live trial): a guess, kept with its picture's shape and spot (vocab.py): her sight was
                # wrong of two of the three window buttons it was asked about, and its words were stored as fact
                if self.vocab.learn(word, dh, fp, "vlm", kind, sd, shape=shape, spot=spot):
                    named += 1
        self.vocab.save()
        return named

    def stats(self) -> dict:
        out = self.vocab.stats(self.per_day)
        out["namer_calls"] = getattr(self.namer, "calls", 0)
        out["seer"] = self.seer.stats() if self.seer is not None else {"on": False, "named": 0}
        return out

    def close(self) -> None:
        try:
            if self.seer is not None:
                self.seer.close()
            self.vocab.save(force=True)
        finally:
            self.kit.close()
