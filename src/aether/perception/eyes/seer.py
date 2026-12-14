"""The seer (M41, 12-14): an optional icon namer on the G16's iGPU, whose words are hints, never her words.

The seer is OmniParser v2's icon_caption model (a fine-tuned Florence-2-base) run by OpenVINO on the G16's Intel
iGPU (deploy/seer). It answers a small HTTP protocol on a unix socket there, which this Mac reaches through an
ssh forward of that socket to ``settings.SEER_SOCKET``:

- ``GET /health`` -> ``{"state": "warming" | "ready" | "failed", "rev", "device"}``;
- ``POST /name`` ``{"items": [{"dh", "png_b64"}]}`` -> ``[{"dh", "name", "score"}]`` (at most 256 crops, 8 MB).

What it says is kept apart from her vocabulary (``Seer``): a hint cache of its own (base/mind/seer.json), keyed by
the picture's dHash and its feature print, with its own cap and its own budget (``AETHER_SEER_NAMES_PER_DAY``). A
hint is never one of her words: the view says it as what a picture *looks like* (``icon ? x-mark (looks like
"close", top right)``), apart from her own guess (``icon "close"? x-mark``), and it becomes a word only as M40's
round 3 lets her sight's guess become one: her own click's effect agreeing with it (``Vocabulary.learn_hint``), or,
in their own right, her word (``NAME``) or a label beside it.

Nothing on the key, type or click path waits for it. ``Eyes.see`` only looks hints up in memory and queues the
pictures worth asking about (``offer``); one background thread crops them (the print recipe: pad 4, 64 px) and asks,
one call at a time, one crop a call (``BATCH``), 2 s each; three failures in a row rest it for 600 s.

12-14 (review): a call that ran out of time leaves the service (one thread) still at work on it, so the client asks
nothing for as long as that call was given (``busy_until``) rather than count the calls queued behind it as failures;
a forward that ended without ever coming up, and a model that failed to load (``/health`` says ``failed``), count as
failures, so they rest too; the forward's ssh is in the daemon's process group, its pid is kept beside the local
socket (an ssh left by a daemon that died is ended at the next start), and it is never started after ``stop``.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import date, timedelta
from pathlib import Path

from .namer import clean_answer
from .vocab import RECIPE, REV, SAME, clean_name, decode, plain, same_look

log = logging.getLogger(__name__)

VERSION = 1
TIMEOUT = 2.0              # one call of one crop: connect, send, answer
PER_CROP = 1.0             # 12-14 (review): and this much more for each further crop of a call
FAILS = 3                  # failures in a row before resting
COOL = 600.0               # the rest
HEALTH_TTL = 60.0          # a "ready" health is trusted this long
BATCH = 1                  # crops a call (12-14, review: at the go bar's 1 s a crop, two left no room in 2 s)
MAX_QUEUE = 32
MAX_HINTS = 500            # ~1 MB of prints
MAX_ASKED = 2000
ASK_AGAIN = 7              # days: a picture that got no usable name
ASK_KEPT = 30              # days: one that has a hint (looked up first, so rarely asked again)
ASK_AFTER_FAIL = 1
IDLE = 5.0                 # the worker's wait with nothing to do
SAVE_EVERY = 60.0
MAX_REPLY = 1 << 20
MAX_RAW = 64               # the seer's own words, kept for scoring, never shown
DH = re.compile(r"[0-9a-f]{16}")
REMOTE_PATH = re.compile(r"/[A-Za-z0-9/_.-]{1,200}")
TARGET = re.compile(r"[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
FILLER = frozenset({"button", "icon", "symbol", "sign", "logo", "image", "picture"})
ARTICLES = frozenset({"a", "an", "the"})


class SeerError(Exception):
    pass


def clean_hint(text) -> str | None:
    """The seer's caption as a hint: lowercase, no article before or "button"/"icon" after, then a name as her
    sight's names are (``clean_answer``: 1-3 plain words) and as every name is (``clean_name``). "A close button"
    is "close"; "a small grey settings gear icon" (five words) is no hint."""
    words = re.sub(r"[.,;:!?\"'`*()\[\]]", " ", str(text or "")).lower().split()
    while words and words[0] in ARTICLES:
        words.pop(0)
    while len(words) > 1 and words[-1] in FILLER:
        words.pop()
    name = clean_answer(" ".join(words)) if words else None
    return clean_name(name) if name else None


# ---------------------------------------------------------------------------- the client


class SeerClient:
    """HTTP/1.0 over a unix socket, stdlib only, with a deadline on the whole call (not on each read)."""

    def __init__(self, path: Path | str, timeout: float = TIMEOUT, fails: int = FAILS, cool: float = COOL,
                 clock=time.monotonic, per_crop: float = PER_CROP):
        self.path = Path(path)
        self.timeout, self.max_fails, self.cool, self.per_crop = timeout, fails, cool, per_crop
        self.clock = clock
        self.fails = 0
        self.rest_until = 0.0
        self.busy_until = 0.0     # a call that ran out of time: the service is still at it until about then
        self.calls = 0
        self.failures = 0
        self.health_at: float | None = None
        self.last_health: dict = {}
        self.last_error = ""

    # --- failures ---

    def cooling(self) -> bool:
        return self.clock() < self.rest_until

    def cool_left(self) -> float:
        return max(0.0, self.rest_until - self.clock())

    def _failed(self, why: str) -> None:
        self.fails += 1
        self.failures += 1
        self.last_error = why[:200]
        self.health_at = None
        if self.fails >= self.max_fails:
            self.fails = 0
            self.rest_until = self.clock() + self.cool
            log.warning("the seer failed %d times in a row (%s): resting %.0f s", self.max_fails, why, self.cool)

    def note_failure(self, why: str) -> None:
        """A failure met outside a call (the forward ended without coming up): counted as a call's."""
        self._failed(why)

    def _ok(self) -> None:
        self.fails = 0

    # --- the wire ---

    def _request(self, method: str, path: str, body: bytes = b"", timeout: float | None = None) -> tuple[int, bytes]:
        timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + timeout

        def left() -> float:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"the seer did not answer in {timeout:.1f} s")
            return remaining

        head = (f"{method} {path} HTTP/1.0\r\nHost: seer\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n\r\n").encode("ascii")
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            conn.settimeout(left())
            conn.connect(str(self.path))
            view = memoryview(head + body)
            while view:
                conn.settimeout(left())
                sent = conn.send(view[:65536])
                view = view[sent:]
            reply = b""
            while True:
                conn.settimeout(left())
                chunk = conn.recv(65536)
                if not chunk:
                    break
                reply += chunk
                if len(reply) > MAX_REPLY:
                    raise SeerError("the seer's answer is too long")
        finally:
            conn.close()
        top, sep, rest = reply.partition(b"\r\n\r\n")
        if not sep:
            raise SeerError("the seer's answer has no head")
        lines = top.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ", 2)
        if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
            raise SeerError(f"the seer's answer begins oddly: {lines[0][:60]!r}")
        length = None
        for line in lines[1:]:
            key, _, value = line.partition(":")
            if key.strip().lower() == "content-length" and value.strip().isdigit():
                length = int(value.strip())
        if length is not None:
            if len(rest) < length:
                raise SeerError("the seer's answer was cut short")
            rest = rest[:length]
        return int(parts[1]), rest

    def _json(self, method: str, path: str, payload=None, timeout: float | None = None):
        body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode("ascii")
        timeout = self.timeout if timeout is None else timeout
        self.calls += 1
        try:
            status, data = self._request(method, path, body, timeout)
            reply = json.loads(data.decode("utf-8")) if data else None
        except (OSError, ValueError, SeerError) as exc:
            if isinstance(exc, TimeoutError):
                # 12-14 (review): the service (one thread) finishes what it was sent; the next call would wait
                # behind it and fail too, so nothing is asked until it has had as long again
                self.busy_until = self.clock() + timeout
            self._failed(f"{type(exc).__name__}: {exc}")
            raise SeerError(str(exc)) from exc
        return status, reply

    # --- the verbs ---

    def health(self) -> dict:
        status, reply = self._json("GET", "/health")
        if status != 200 or not isinstance(reply, dict) or reply.get("state") not in ("warming", "ready", "failed"):
            self._failed(f"health: HTTP {status}")
            raise SeerError(f"the seer's health is unreadable (HTTP {status})")
        self.last_health = {k: reply.get(k) for k in ("state", "rev", "device")}
        if reply["state"] == "failed":   # 12-14 (review): its model did not load; asked again only after a rest
            self._failed(f"the seer's model did not load: {str(reply.get('error') or '')[:120]}")
            return self.last_health
        self._ok()
        self.health_at = self.clock() if reply["state"] == "ready" else None
        return self.last_health

    def ready(self) -> bool:
        """Up and warm: not resting, and a ready health seen within a minute (else asked now). A seer still warming
        is no failure; one that cannot be reached, or whose model failed to load, is. Not asked while the service is
        still at a call that ran out of time (``busy_until``)."""
        if self.cooling() or self.clock() < self.busy_until:
            return False
        if self.health_at is not None and self.clock() - self.health_at < HEALTH_TTL:
            return True
        try:
            return self.health().get("state") == "ready"
        except SeerError:
            return False

    def name(self, items: list[tuple[str, bytes]]) -> dict[str, tuple[str | None, float]]:
        """{dh: (the seer's words or None, score)} for (dh, png) crops; SeerError (and a failure counted) when the
        call or its answer is wrong in any way."""
        if not items:
            return {}
        payload = {"items": [{"dh": dh, "png_b64": base64.b64encode(png).decode("ascii")} for dh, png in items]}
        status, reply = self._json("POST", "/name", payload,
                                   timeout=self.timeout + self.per_crop * (len(items) - 1))
        asked = [dh for dh, _ in items]
        if status != 200 or not isinstance(reply, list) or len(reply) != len(items):
            self._failed(f"name: HTTP {status}")
            raise SeerError(f"the seer could not name them (HTTP {status})")
        out: dict[str, tuple[str | None, float]] = {}
        for row in reply:
            if not isinstance(row, dict) or row.get("dh") not in asked or row["dh"] in out:
                self._failed("name: an answer for a picture not asked about")
                raise SeerError("the seer answered about a picture it was not asked about")
            words, score = row.get("name"), row.get("score", 0.0)
            if words is not None and not isinstance(words, str):
                words = None
            try:
                score = float(score)
            except (TypeError, ValueError):
                score = 0.0
            if not math.isfinite(score):
                score = 0.0
            out[row["dh"]] = ((words or "")[:200] or None, min(1.0, max(0.0, score)))
        self._ok()
        return out


# ---------------------------------------------------------------------------- the forward


def _forward_options() -> list[str]:
    """vm/remote.py's ssh options (no config file, a pinned host key, no agent, no X11, no master), less the one that
    would clear the forward this needs, plus what a forward-only connection wants."""
    from aether.vm.remote import SSH_OPTIONS

    out, args = [], list(SSH_OPTIONS)
    i = 0
    while i < len(args):
        if args[i] == "-o" and i + 1 < len(args) and args[i + 1].startswith("ClearAllForwardings"):
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out + ["-N", "-o", "ExitOnForwardFailure=yes", "-o", "StreamLocalBindUnlink=yes",
                  "-o", "StreamLocalBindMask=0177"]


def _command_of(pid: int) -> tuple[int, str] | None:
    """A process's parent and command line (ps, as on macOS and Linux), or None when there is no such process."""
    try:
        done = subprocess.run(["ps", "-o", "ppid=,command=", "-p", str(int(pid))], capture_output=True, text=True,
                              timeout=5)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    ppid, _, line = done.stdout.strip().partition(" ")
    if done.returncode != 0 or not ppid.isdigit():
        return None
    return int(ppid), line.strip()


class SeerTunnel:
    """``ssh -N -L <local socket>:<the seer's socket> <user>@<G16>``, kept up by the seer's thread: started when it is
    needed, started again (at most every 30 s) when it died, stopped at shutdown. Its key may only forward (README).

    12-14 (review): the ssh stays in the daemon's process group (launchd's stop of the daemon ends it too); its pid
    is kept beside the local socket (``seer.pid``), and at the first start an ssh of this same forward left by a
    daemon that died is ended; a stale local socket is removed before ssh starts (else the forward looked up while
    ssh was still logging in); a forward that ended without ever coming up is a failure (``take_failure``); and once
    stopped it is never started again."""

    RESTART_EVERY = 30.0

    def __init__(self, target: str, key: Path | str, known_hosts: Path | str, local: Path | str,
                 remote: str = "/run/aether-seer/seer.sock", *, ssh: str = "ssh", popen=subprocess.Popen,
                 clock=time.monotonic, command_of=_command_of, kill=os.kill):
        if not TARGET.fullmatch(target or ""):
            raise SeerError(f"AETHER_SEER_HOST must look like user@host, not {target!r}")
        if not REMOTE_PATH.fullmatch(remote or "") or ".." in remote:
            raise SeerError(f"not a plain socket path: {remote!r}")
        self.local = Path(local)
        if ":" in str(self.local) or any(c.isspace() for c in str(self.local)):
            raise SeerError(f"the local socket path may hold no ':' or space: {self.local}")
        self.pidfile = self.local.with_suffix(".pid")
        self.target, self.remote, self.ssh = target, remote, ssh
        self.key, self.known_hosts = Path(key).expanduser(), Path(known_hosts).expanduser()
        self.popen, self.clock, self.command_of, self.kill = popen, clock, command_of, kill
        self.process = None
        self.started_at: float | None = None
        self.starts = 0
        self.stopped = False
        self.up_seen = False
        self.failure: str | None = None
        self._orphans_checked = False
        self._errors = None
        self._lock = threading.RLock()

    def forward(self) -> str:
        return f"{self.local}:{self.remote}"

    def argv(self) -> list[str]:
        return [self.ssh, *_forward_options(), "-i", str(self.key), "-o", f"UserKnownHostsFile={self.known_hosts}",
                "-L", self.forward(), self.target]

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def take_failure(self) -> str | None:
        """Why the last forward ended without ever coming up (once), or None."""
        with self._lock:
            why, self.failure = self.failure, None
            return why

    def ensure(self) -> bool:
        """Is the forward up (its process alive and its socket there)? Starts it when it is not and may be."""
        with self._lock:
            if self.stopped:
                return False
            if self.alive():
                if self.local.exists():
                    self.up_seen = True
                    return True
                return False
            if self.process is not None:
                self._reap()
            if self.started_at is not None and self.clock() - self.started_at < self.RESTART_EVERY:
                return False
            self.local.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not self._orphans_checked:
                self._orphans_checked = True
                self._end_orphan()
            self._unlink_local()
            self._errors = tempfile.TemporaryFile()
            self.up_seen = False
            try:
                self.process = self.popen(self.argv(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=self._errors)
            except OSError as exc:
                log.warning("the seer's forward could not start: %s", exc)
                self.process = None
                self.failure = f"the forward could not start: {exc}"
            else:
                self._write_pid()
            self.started_at = self.clock()
            self.starts += 1
            return False   # it needs a moment to log in; the next call finds it

    def _unlink_local(self) -> None:
        try:
            if self.local.is_socket():
                self.local.unlink()
        except OSError:
            pass

    def _write_pid(self) -> None:
        pid = getattr(self.process, "pid", None)
        if not isinstance(pid, int):
            return
        try:
            tmp = self.pidfile.with_suffix(".pid.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"{pid}\n")
            os.replace(tmp, self.pidfile)
        except OSError as exc:
            log.info("could not keep the forward's pid: %s", exc)

    def _drop_pid(self) -> None:
        try:
            self.pidfile.unlink()
        except OSError:
            pass

    def _end_orphan(self) -> None:
        """An ssh of this very forward left by a daemon that died: its pid in seer.pid, its command line ours, and
        its parent gone (it was handed to init/launchd, pid 1), so a forward another live process keeps is left."""
        try:
            pid = int(self.pidfile.read_text().strip())
        except (OSError, ValueError):
            return
        try:
            if pid > 1 and pid != os.getpid():
                ppid, line = self.command_of(pid) or (0, "")
                if ppid == 1 and f"-L {self.forward()} " in f"{line} " and self.target in line.split():
                    self.kill(pid, signal.SIGTERM)
                    log.info("ended the seer's forward left by a daemon before (pid %d)", pid)
        except OSError as exc:
            log.info("could not end the forward left before (pid %d): %s", pid, exc)
        self._drop_pid()

    def _reap(self) -> None:
        said = ""
        if self._errors is not None:
            try:
                self._errors.seek(0)
                said = self._errors.read()[-300:].decode("utf-8", "replace").strip()
                self._errors.close()
            except (OSError, ValueError):
                pass
            self._errors = None
        code = self.process.poll() if self.process is not None else None
        log.info("the seer's forward ended (exit %s)%s", code, f": {said}" if said else "")
        if not self.up_seen and not self.stopped:
            self.failure = f"the forward ended before it came up (exit {code}){': ' + said if said else ''}"[:200]
        self.process = None
        self._drop_pid()

    def stop(self) -> None:
        with self._lock:
            self.stopped = True
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    try:
                        self.process.wait(3)
                    except subprocess.TimeoutExpired:
                        pass
            if self.process is not None:
                self._reap()
            self._unlink_local()


# ---------------------------------------------------------------------------- the hints


class Seer:
    """The seer's hints and the one thread that asks it. ``hint`` and ``offer`` run on the eyes' own thread and
    only touch memory (a lock held for a lookup); ``step`` (the thread's, or a test's) crops and calls."""

    def __init__(self, client: SeerClient, crop, path: Path | str | None = None, per_day: int = 300,
                 today=None, clock=time.monotonic, tunnel: SeerTunnel | None = None, min_score: float = 0.0,
                 batch: int = BATCH):
        self.client, self.crop, self.tunnel = client, crop, tunnel
        self.path = Path(path) if path else None
        self.per_day, self.min_score, self.batch = per_day, min_score, max(1, batch)
        self.today = today or (lambda: date.today().isoformat())
        self.clock = clock
        self.on = False
        self.hints: list[dict] = []
        self._vecs: list = []
        self.asked: dict[str, str] = {}
        self.day = self.today()
        self.named_today = 0       # crops answered today (the budget)
        self.named = 0             # hints kept, all time
        self.promoted = 0          # hints her own click made into words
        self.queue: OrderedDict[str, tuple] = OrderedDict()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.dirty = False
        self._saved = clock()
        self.load()

    # --- the file ---

    def load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        hints = [h for h in data.get("hints") or [] if isinstance(h, dict) and clean_name(h.get("name") or "")]
        for h in hints:   # every key a lookup may set is there, so a save never sees a hint grow
            h["dh"] = [d for d in h.get("dh") or [] if DH.fullmatch(str(d))][-8:]
            h.setdefault("last", h.get("day") or self.today())
        if data.get("rev") != REV or data.get("recipe") != RECIPE:
            for h in hints:   # another print model or crop: the hashes stay, the prints go
                h["fp"] = None
        self.hints = hints[-MAX_HINTS:]
        self._vecs = [decode(h["fp"]) if h.get("fp") else None for h in self.hints]
        self.asked = {k: str(v) for k, v in (data.get("asked") or {}).items() if DH.fullmatch(str(k))}
        self.day = str(data.get("day") or self.today())
        self.named_today = int(data.get("named_today") or 0)
        self.named = int(data.get("named") or len(self.hints))
        self.promoted = int(data.get("promoted") or 0)
        self._roll()

    def save(self, force: bool = False) -> bool:
        if self.path is None:
            return False
        with self._lock:
            if not (self.dirty or force):
                return False
            cutoff = (date.fromisoformat(self.today()) - timedelta(days=1)).isoformat()
            self.asked = dict(list({k: v for k, v in self.asked.items() if v > cutoff}.items())[-MAX_ASKED:])
            data = {"v": VERSION, "on": self.on, "saved": time.time(), "day": self.day,
                    "named_today": self.named_today, "named": self.named, "promoted": self.promoted, "rev": REV,
                    "recipe": RECIPE, "hints": list(self.hints), "asked": dict(self.asked)}
            self.dirty = False
            self._saved = self.clock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)
        return True

    # --- the day's budget ---

    def _roll(self) -> None:
        day = self.today()
        if day != self.day:
            self.day, self.named_today = day, 0
            self.dirty = True

    def left(self) -> int:
        self._roll()
        return max(0, self.per_day - self.named_today)

    def _later(self, days: int) -> str:
        return (date.fromisoformat(self.today()) + timedelta(days=days)).isoformat()

    # --- on the eyes' thread ---

    def _find(self, dh: str, fp: str | None, sd: float, shape: str) -> int | None:
        if not plain(dh, sd):
            for i, h in enumerate(self.hints):
                if dh in (h.get("dh") or []):
                    return i
        vec = decode(fp) if fp else None
        if vec is None:
            return None
        best = None
        for i, other in enumerate(self._vecs):
            if other is None:
                continue
            d = math.dist(vec, other)
            if d <= SAME and (best is None or d < best[1]):
                best = (i, d)
        if best is None:
            return None
        kept = self.hints[best[0]].get("shape") or ""
        # 12-14 (round 3): nothing spreads by print to a picture that does not look like it
        return best[0] if not (shape and kept) or same_look(shape, kept) else None

    def hint(self, dh: str, fp: str | None = None, sd: float = 99.0, shape: str = "") -> str | None:
        """What the seer said this picture looks like, or None."""
        with self._lock:
            i = self._find(dh, fp, sd, shape)
            if i is None:
                return None
            h = self.hints[i]
            if h.get("last") != self.today():
                h["last"] = self.today()
                self.dirty = True
            return h["name"]

    def offer(self, dh: str, png: bytes, box, fp: str | None = None, sd: float = 99.0, shape: str = "") -> bool:
        """Queue a picture to ask about (the caller has seen that it has no word and is not mixed): not plain, no
        hint yet, not asked lately, room in the queue and in the day's budget. The frame is kept by reference until
        the thread crops it."""
        if not self.on or not DH.fullmatch(dh or "") or plain(dh, sd) or not box:
            return False
        with self._lock:
            self._roll()
            if dh in self.queue or len(self.queue) >= MAX_QUEUE:
                return False
            if self.named_today + len(self.queue) >= self.per_day:
                return False
            if self.asked.get(dh, "") > self.today() or self._find(dh, fp, sd, shape) is not None:
                return False
            self.queue[dh] = (png, tuple(int(v) for v in box), fp, shape)
        self._wake.set()
        return True

    # --- the thread ---

    def start(self, thread: bool = True) -> None:
        self.on = True
        self.dirty = True
        self.save()
        if thread and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="eyes-seer", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.step()
            except Exception as exc:  # noqa: BLE001 - the seer is a nicety; its thread must not die
                log.warning("the seer's step failed: %s", exc)
                worked = False
            if self.clock() - self._saved >= SAVE_EVERY:
                try:
                    self.save()
                except OSError as exc:
                    log.info("could not keep the seer's hints: %s", exc)
            if not worked:
                wait = self.client.cool_left() if self.client.cooling() else IDLE
                self._wake.wait(min(max(wait, 0.5), COOL))
                self._wake.clear()

    def step(self) -> bool:
        """Ask about up to ``batch`` queued pictures; True when an answer came."""
        with self._lock:
            self._roll()
            if not self.queue or self.named_today >= self.per_day:
                return False
        if self.client.cooling() or self._stop.is_set():
            return False
        if self.tunnel is not None:
            up = self.tunnel.ensure()
            why = self.tunnel.take_failure()
            if why:   # 12-14 (review): a forward that never came up rests the seer as a failed call does
                self.client.note_failure(why)
            if not up:
                return False
        if not self.client.ready():
            return False
        with self._lock:
            take = []
            while self.queue and len(take) < min(self.batch, self.per_day - self.named_today):
                take.append(self.queue.popitem(last=False))
        items, kept = [], {}
        for dh, (png, box, fp, shape) in take:
            try:
                items.append((dh, self.crop(png, box)))
                kept[dh] = (fp, shape)
            except Exception as exc:  # noqa: BLE001 - a crop that fails is not asked about today
                log.info("no crop for the seer: %s", exc)
                with self._lock:
                    self.asked[dh] = self._later(ASK_AFTER_FAIL)
                    self.dirty = True
        if not items:
            return False
        try:
            answers = self.client.name(items)
        except SeerError as exc:
            log.info("the seer could not name %d pictures: %s", len(items), exc)
            with self._lock:
                for dh, _ in items:
                    self.asked[dh] = self._later(ASK_AFTER_FAIL)
                self.dirty = True
            return False
        with self._lock:
            for dh, _ in items:
                raw, score = answers.get(dh, (None, 0.0))
                self.named_today += 1
                name = clean_hint(raw) if raw else None
                if name is None or score < self.min_score:
                    self.asked[dh] = self._later(ASK_AGAIN)
                    continue
                fp, shape = kept[dh]
                self._keep(dh, fp, shape, name, raw, score)
                self.asked[dh] = self._later(ASK_KEPT)
            self.dirty = True
        return True

    def _keep(self, dh: str, fp: str | None, shape: str, name: str, raw: str, score: float) -> None:
        self.hints.append({"dh": [dh], "fp": fp if fp and decode(fp) is not None else None, "shape": shape or "",
                           "name": name, "raw": str(raw)[:MAX_RAW], "score": round(score, 4),
                           "day": self.today(), "last": self.today()})
        self._vecs.append(decode(fp) if fp else None)
        self.named += 1
        while len(self.hints) > MAX_HINTS:   # the one least lately seen goes (the oldest of those first)
            i = min(range(len(self.hints)), key=lambda k: self.hints[k].get("last") or "")
            del self.hints[i]
            del self._vecs[i]

    def note_promoted(self) -> None:
        with self._lock:
            self.promoted += 1
            self.dirty = True

    def state(self) -> str:
        if not self.on:
            return "off"
        if self.client.cooling():
            return "cooling"
        return str((self.client.last_health or {}).get("state") or "unknown")

    def stats(self) -> dict:
        with self._lock:
            return {"on": self.on, "state": self.state(), "named": self.named, "named_today": self.named_today,
                    "left": self.left(), "hints": len(self.hints), "promoted": self.promoted,
                    "queued": len(self.queue), "calls": self.client.calls, "failures": self.client.failures}

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=TIMEOUT + 3)
            self._thread = None
        if self.tunnel is not None:
            try:
                self.tunnel.stop()
            except Exception as exc:  # noqa: BLE001
                log.info("the seer's forward did not stop cleanly: %s", exc)
        self.on = False
        try:
            self.save(force=True)
        except OSError as exc:
            log.info("could not keep the seer's hints: %s", exc)
