#!/usr/bin/env python3
"""Aether guest agent: the VM's screen, keyboard and mouse over vsock (runs inside the VM).

Listens on vsock port 5000. Each line is a JSON request {"id", "op", "params"};
each reply is one JSON line. Stdlib only, plus the X tools xdotool and
ImageMagick's ``import``. It runs as the unprivileged user ``aether`` on the
Xvfb display :0. File operations are confined to /srv/world.
"""

import base64
import hashlib
import json
import os
import resource  # imported here, not in a forked child: an import there can fail in a threaded agent
import select
import signal
import socket
import subprocess
import threading
import time

PORT = 5000
WORLD = "/srv/world"
DISPLAY = {"DISPLAY": ":0"}
APPS = {"mousepad": ["mousepad"], "xterm": ["xterm"]}
KEYS = {"Enter": "Return", "Backspace": "BackSpace", "Ctrl+S": "ctrl+s", "Ctrl+N": "ctrl+n", "Ctrl+A": "ctrl+a",
        "Ctrl+Q": "ctrl+q", "Escape": "Escape", "Tab": "Tab",
        # M55: for the games' menus
        "Left": "Left", "Right": "Right", "Up": "Up", "Down": "Down", "Space": "space"}


class Fault(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def x(*args, data=None, timeout=15):
    done = subprocess.run(args, capture_output=True, timeout=timeout, env={**os.environ, **DISPLAY}, input=data)
    if done.returncode != 0:
        raise Fault("X_FAILED", f"{args[0]}: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout


class Screen:
    def __init__(self):
        self.frame = 0
        self.digest = None
        self.lock = threading.Lock()

    def pointer(self):
        info = dict(line.split("=", 1) for line in x("xdotool", "getmouselocation", "--shell").decode().split())
        return [int(info["X"]), int(info["Y"])]

    def focus(self):
        try:
            return x("xdotool", "getactivewindow", "getwindowname").decode(errors="replace").strip()
        except Fault:
            return ""

    def capture(self):
        png = x("import", "-silent", "-window", "root", "-depth", "8", "png:-", timeout=30)
        rgb = x("convert", "png:-", "-resize", "25%", "rgb:-", data=png)  # cheap change detection
        with self.lock:
            digest = hashlib.sha256(rgb).hexdigest()
            if digest != self.digest:
                if self.digest is not None:
                    self.frame += 1
                self.digest = digest
            frame = self.frame
        size = x("identify", "-format", "%w %h", "png:-", data=png).decode().split()
        return {"width": int(size[0]), "height": int(size[1]), "frame": frame, "focus": self.focus(),
                "pointer": self.pointer(), "png": base64.b64encode(png).decode("ascii")}


def world_path(path):
    full = os.path.realpath(os.path.join(WORLD, path))
    if not (full == WORLD or full.startswith(WORLD + "/")):
        raise Fault("OUTSIDE_WORLD", f"{path} is outside {WORLD}")
    return full


SCREEN = Screen()


def op_key(key):
    if key in KEYS:
        x("xdotool", "key", "--clearmodifiers", KEYS[key])
    elif len(key) == 1:
        x("xdotool", "type", "--delay", "0", "--", key)
    else:
        raise Fault("INVALID_KEY", f"unknown key {key!r}")
    return {}


def op_launch(app, file=None):
    if app not in APPS:
        raise Fault("NOT_ALLOWED", f"{app} is not an allowed app")
    args = APPS[app] + ([world_path(file)] if file and app == "mousepad" else [])
    # settings in memory: a VM stopped mid-edit must not greet the next boot with a "restore session?" dialog
    env = {**os.environ, **DISPLAY, "GSETTINGS_BACKEND": "memory", "NO_AT_BRIDGE": "1"}
    subprocess.Popen(args, cwd=WORLD, env=env, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return {}


def op_read(path):
    with open(world_path(path), "rb") as fh:
        return {"data": base64.b64encode(fh.read()).decode("ascii")}


def op_write(path, data):
    full = world_path(path)
    with open(full, "wb") as fh:
        fh.write(base64.b64decode(data))
    return {"bytes": os.path.getsize(full)}


def op_list(path="."):
    full = world_path(path)
    return {"entries": sorted(e + ("/" if os.path.isdir(os.path.join(full, e)) else "") for e in os.listdir(full))}


PYTHON = "/usr/bin/python3"
RUN_LIMIT = 20  # seconds (the host waits 30 s for any reply)
OUTPUT_LIMIT = 8000  # characters of stdout and of stderr
# M42 (docs/m42.md §4): how a program may run. "workshop" is what py.run always did. "online" is the net VM's:
# 120 s (the host waits 140 s), no address-space cap (V8, the JVM and some Go/Rust binaries reserve far more
# than 1 GB; the VM's 4 GB is the real cap), files up to 256 MB, so a program can download one and run it.
PROFILES = {
    "workshop": {"seconds": RUN_LIMIT, "as": 384 << 20, "fsize": 4 << 20, "nproc": 64},
    "online": {"seconds": 120, "as": None, "fsize": 256 << 20, "nproc": 64},
}
# M42: the guest's only way out is the forwarder on 127.0.0.1:3128 (socat to the G16's proxy over vsock); the
# proxy's CA is in the system store of the golden-net image. Constant: nothing the host sends is put here.
CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
PROXY_ENV = {
    "http_proxy": "http://127.0.0.1:3128", "https_proxy": "http://127.0.0.1:3128",
    "HTTP_PROXY": "http://127.0.0.1:3128", "HTTPS_PROXY": "http://127.0.0.1:3128",
    "no_proxy": "localhost,127.0.0.1", "NO_PROXY": "localhost,127.0.0.1",
    "SSL_CERT_FILE": CA_BUNDLE, "REQUESTS_CA_BUNDLE": CA_BUNDLE, "CURL_CA_BUNDLE": CA_BUNDLE, "PIP_CERT": CA_BUNDLE,
}


def _limits(cpu=True, profile="workshop"):
    rules = PROFILES[profile]
    pairs = ((resource.RLIMIT_CPU, rules["seconds"]),) if cpu else ()
    if rules["as"] is not None:
        pairs += ((resource.RLIMIT_AS, rules["as"]),)
    pairs += ((resource.RLIMIT_FSIZE, rules["fsize"]), (resource.RLIMIT_NPROC, rules["nproc"]))
    for limit, value in pairs:
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):  # not every kernel takes every limit (tests run this on macOS)
            pass


def _kill_group(pgid):
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _zombie_or_gone(pid, proc_root):
    try:
        with open(os.path.join(proc_root, str(pid), "stat"), "rb") as fh:
            return fh.read().rsplit(b")", 1)[1].split()[0] in (b"Z", b"X")
    except (OSError, IndexError):
        return True


def sweep_cgroup(proc_root="/proc", cgroup_root="/sys/fs/cgroup", rounds=5):
    """Kill every process of the agent's own cgroup (aether-agent.service) but the agent (M42, 12-14 review).
    A program cannot leave that cgroup (its folder belongs to root), so this also catches what double-forked
    or called setsid(). Only after an online run: the online VM runs nothing else of the agent's. Returns the
    pids it signalled; nothing where there is no cgroup v2 (the Mac's tests)."""
    try:
        with open(os.path.join(proc_root, "self", "cgroup")) as fh:
            group = next(line[3:].strip() for line in fh if line.startswith("0::"))
    except (OSError, StopIteration):
        return []
    procs = os.path.join(cgroup_root, group.lstrip("/"), "cgroup.procs")
    me, killed = os.getpid(), []
    for _ in range(rounds):
        try:
            with open(procs) as fh:
                pids = [int(p) for p in fh.read().split() if p.isdigit()]
        except OSError:
            return killed
        left = [p for p in pids if p != me and not _zombie_or_gone(p, proc_root)]
        if not left:
            break
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
                killed.append(pid)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.05)
    return killed


def run_limit(timeout, profile):
    """How long a run may take: what the host asked, at most the profile's cap."""
    return min(float(timeout), PROFILES[profile]["seconds"])


def op_run(path, timeout=RUN_LIMIT, proxy=False, profile="workshop"):
    """Run a Python file of the world with python3, in the world, limited; never with the display.
    ``proxy`` and ``profile`` (M42): the proxy's variables, and the online VM's limits.

    12-14 (review): the program gets its own session, and when it exits (or its time is up) its whole process
    group is killed, so a child it left behind neither holds the reply up (it kept the pipes open, and the run
    looked like a timeout) nor outlives the run. After an online run everything else in the agent's cgroup is
    killed too (a double fork leaves the group, never the cgroup), so the 120 s cap is the time online."""
    if not isinstance(proxy, bool):
        raise Fault("BAD_REQUEST", "proxy must be true or false")
    if not isinstance(profile, str) or profile not in PROFILES:
        raise Fault("BAD_REQUEST", f"profile must be one of {', '.join(PROFILES)}")
    full = world_path(path)
    if not full.endswith(".py") or not os.path.isfile(full):
        raise Fault("NOT_FOUND", f"{path} is not a Python file in the world")
    env = {"PATH": "/usr/bin:/bin", "HOME": WORLD, "LANG": "C.UTF-8", **(PROXY_ENV if proxy else {})}
    limit = run_limit(timeout, profile)
    started = time.monotonic()
    proc = subprocess.Popen([PYTHON, "-I", full], cwd=os.path.dirname(full), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, preexec_fn=lambda: _limits(profile=profile),
                            stdin=subprocess.DEVNULL, env=env, start_new_session=True)
    keep = OUTPUT_LIMIT * 4  # bytes of each stream kept while reading (a program may print far more)
    bufs = {proc.stdout.fileno(): bytearray(), proc.stderr.fileno(): bytearray()}
    reading, done_at, late = list(bufs), None, False

    def end_run():
        _kill_group(proc.pid)  # the program is done or out of time: whatever it started goes too
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if profile == "online":
            sweep_cgroup()
        return time.monotonic()

    try:
        while reading:
            if done_at is None and (proc.poll() is not None or time.monotonic() - started >= limit):
                late = proc.poll() is None
                done_at = end_run()
            if done_at is not None and time.monotonic() - done_at > 2.0:
                break  # something outside the group still holds a pipe (a workshop setsid): stop reading
            for fd in select.select(reading, [], [], 0.1)[0]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    reading.remove(fd)
                    continue
                bufs[fd] += chunk
                if len(bufs[fd]) > keep:
                    del bufs[fd][:-keep]
        if done_at is None:  # the program closed both streams but goes on
            try:
                proc.wait(timeout=max(0.0, limit - (time.monotonic() - started)))
            except subprocess.TimeoutExpired:
                late = True
            end_run()
    finally:
        proc.stdout.close()
        proc.stderr.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    code = None if late else proc.returncode
    out, err = (bytes(b) for b in bufs.values())
    if late:
        err += b"\n[stopped: took too long]"
    return {"code": code, "seconds": round(time.monotonic() - started, 2),
            "stdout": out.decode(errors="replace")[-OUTPUT_LIMIT:],
            "stderr": err.decode(errors="replace")[-OUTPUT_LIMIT:]}


def op_mkdir(path):
    os.makedirs(world_path(path), exist_ok=True)
    return {}


# ---------------------------------------------------------------------------
# Games (M30): a text adventure through dfrotz, chess against Stockfish
# ---------------------------------------------------------------------------

GAMES = os.path.join(WORLD, "games")
DFROTZ = "/usr/games/dfrotz"
STOCKFISH = "/usr/games/stockfish"


class Story:
    """One text adventure at a time, kept running between calls."""

    def __init__(self):
        self.process = None
        self.lock = threading.Lock()

    def _read(self, quiet=0.6, limit=8.0):
        import select
        out, start, last = b"", time.monotonic(), None
        fd = self.process.stdout.fileno()
        while time.monotonic() - start < limit:
            ready, _, _ = select.select([fd], [], [], 0.1)
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                out += chunk
                last = time.monotonic()
            elif last is not None and time.monotonic() - last > quiet and out.rstrip().endswith(b">"):
                break
            elif last is not None and time.monotonic() - last > 2.5:
                break
        return out.decode(errors="replace")[-6000:]

    def start(self, game, seed=1):
        path = world_path(os.path.join("games", game))
        if not os.path.isfile(path):
            raise Fault("NOT_FOUND", f"no game {game}")
        with self.lock:
            self.stop_locked()
            self.process = subprocess.Popen([DFROTZ, "-m", "-p", "-q", "-s", str(int(seed)), "-w", "90", path],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, cwd=GAMES,
                                            preexec_fn=lambda: _limits(cpu=False))  # a story waits for hours
            return {"text": self._read()}

    def send(self, command):
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                raise Fault("NO_GAME", "no game is running")
            self.process.stdin.write(command.replace("\n", " ")[:200].encode() + b"\n")
            self.process.stdin.flush()
            return {"text": self._read(), "running": self.process.poll() is None}

    def stop_locked(self):
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(5)
        self.process = None

    def stop(self):
        with self.lock:
            self.stop_locked()
        return {}


STORY = Story()


def op_games():
    return {"games": sorted(e for e in os.listdir(GAMES) if not e.startswith("."))} if os.path.isdir(GAMES) \
        else {"games": []}


class Stockfish:
    """Stockfish over UCI: the board, the legal moves and one reply; no chess library needed."""

    def __init__(self):
        self.lock = threading.Lock()

    def _ask(self, sf, line, until, limit=10.0):
        sf.stdin.write((line + "\n").encode())
        sf.stdin.flush()
        lines, start = [], time.monotonic()
        while time.monotonic() - start < limit:
            text = sf.stdout.readline().decode(errors="replace").rstrip("\n")
            if text == "" and sf.poll() is not None:
                break
            lines.append(text)
            if until(text):
                break
        return lines

    def play(self, moves=(), skill=1, think_ms=100, engine=True):
        with self.lock:
            sf = subprocess.Popen([STOCKFISH], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, preexec_fn=lambda: _limits(cpu=False))
            try:
                self._ask(sf, "uci", lambda l: l == "uciok")
                for option in (f"setoption name Skill Level value {max(0, min(20, int(skill)))}",
                               "setoption name Threads value 1", "setoption name Hash value 16"):
                    sf.stdin.write((option + "\n").encode())
                self._ask(sf, "isready", lambda l: l == "readyok")
                position = "position startpos" + (" moves " + " ".join(moves) if moves else "")
                legal = self._legal(sf, position)
                if moves:  # the last move must have been legal from the position before it
                    before = self._legal(sf, "position startpos" + (" moves " + " ".join(moves[:-1])
                                                                    if len(moves) > 1 else ""))
                    if moves[-1] not in before:
                        raise Fault("ILLEGAL", f"{moves[-1]} is not a legal move here")
                reply = None
                if engine and legal:
                    sf.stdin.write((position + "\n").encode())
                    out = self._ask(sf, f"go movetime {max(10, min(2000, int(think_ms)))}",
                                    lambda l: l.startswith("bestmove"))
                    best = out[-1].split()[1] if out and out[-1].startswith("bestmove") else "(none)"
                    if best != "(none)":
                        reply = best
                        moves = list(moves) + [best]
                        position = "position startpos moves " + " ".join(moves)
                        legal = self._legal(sf, position)
                sf.stdin.write((position + "\n").encode())
                board = self._ask(sf, "d", lambda l: l.startswith("Checkers"))
                fen = next((l[5:] for l in board if l.startswith("Fen: ")), "")
                checkers = next((l[10:].strip() for l in board if l.startswith("Checkers:")), "")
                picture = "\n".join(l for l in board if l.startswith((" +", " |")) or l.strip().startswith("a   b"))
                over = not legal
                return {"reply": reply, "board": picture, "fen": fen, "legal": legal,
                        "turn": "white" if " w " in fen else "black", "check": bool(checkers), "over": over,
                        "result": ("checkmate" if checkers else "stalemate") if over else None}
            finally:
                sf.kill()
                sf.wait(5)

    def review(self, moves=(), depth=8, last=None):
        """What a strong engine thinks of the game (M30): for each of the ``last`` positions (all, if None),
        the score in centipawns from white's side and the engine's best move there. Aether uses it to look
        before it moves and to learn from a finished game."""
        import re
        moves = list(moves)
        depth = max(1, min(12, int(depth)))
        first = 0 if last is None else max(0, len(moves) + 1 - max(1, int(last)))
        with self.lock:
            sf = subprocess.Popen([STOCKFISH], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, preexec_fn=lambda: _limits(cpu=False))
            try:
                self._ask(sf, "uci", lambda l: l == "uciok")
                for option in ("setoption name Threads value 1", "setoption name Hash value 16"):
                    sf.stdin.write((option + "\n").encode())
                self._ask(sf, "isready", lambda l: l == "readyok")
                evals = []
                for ply in range(first, len(moves) + 1):
                    position = "position startpos" + (" moves " + " ".join(moves[:ply]) if ply else "")
                    sf.stdin.write((position + "\n").encode())
                    out = self._ask(sf, f"go depth {depth}", lambda l: l.startswith("bestmove"), limit=20.0)
                    best = out[-1].split()[1] if out and out[-1].startswith("bestmove") else "(none)"
                    score = None
                    for line in out:
                        found = re.search(r"\bscore (cp|mate) (-?\d+)", line)
                        if found:
                            value = int(found.group(2))
                            score = value if found.group(1) == "cp" else (10000 if value > 0 else -10000)
                    if score is not None and ply % 2 == 1:
                        score = -score  # the engine scores for the side to move; black moves on odd plies
                    evals.append({"ply": ply, "white": score, "best": None if best == "(none)" else best})
                return {"evals": evals}
            finally:
                sf.kill()
                sf.wait(5)

    def _legal(self, sf, position):
        sf.stdin.write((position + "\n").encode())
        out = self._ask(sf, "go perft 1", lambda l: l.startswith("Nodes searched"))
        import re
        return sorted(l.split(":")[0] for l in out if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?: \d+", l.strip()))


CHESS = Stockfish()


# ---------------------------------------------------------------------------
# Arcade (M55, docs/m55.md): real-time games from Debian, played by a controller she writes. The agent reads the
# screen straight from the X server (XGetImage through ctypes, a few ms a frame), shrinks it, hands it to her
# controller (its own process: python3 -I, limited, no DISPLAY) and holds the keys it names (XTest), at most
# ARCADE_FPS times a second. No model is in the loop while it plays.
# ---------------------------------------------------------------------------

GAME_DIR = WORLD + "/play"   # the games' HOME: their settings and saves, in the world
# the six games the user agreed to (12-23); argv fixed here, nothing the host sends is put in it
ARCADE_GAMES = {   # flags as each game's --help on the image gives them (probed 12-23)
    "frozen-bubble": ["/usr/games/frozen-bubble", "--no-fullscreen", "--no-sound"],
    "chromium-bsu": ["/usr/games/chromium-bsu", "--window", "--noaudio"],
    "pingus": ["/usr/games/pingus", "--window", "--disable-sound", "--disable-music"],
    "xmoto": ["/usr/games/xmoto", "--nosound", "--nowww"],
    "supertux": ["/usr/games/supertux2", "--disable-sound", "--disable-music"],
    "hedgewars": ["/usr/games/hedgewars"],
}
GAME_ENV = {"LIBGL_ALWAYS_SOFTWARE": "1", "SDL_AUDIODRIVER": "dummy", "GALLIUM_DRIVER": "llvmpipe",
            "LP_NUM_THREADS": "2", "QT_QPA_PLATFORM": "xcb"}
# keys a controller may hold (X keysym names); letters and digits are added below
ARCADE_KEYS = frozenset({"Left", "Right", "Up", "Down", "space", "Return", "Escape", "Shift_L", "Control_L",
                         "Alt_L", "Tab", "BackSpace"} | set("abcdefghijklmnopqrstuvwxyz0123456789"))
ARCADE_MAX_SECONDS = 25   # the host waits 30 s for any reply
ARCADE_FPS = 20
ARCADE_STEP = 4           # 1024x768 becomes 256x192
ARCADE_HELD = 6           # keys held at once, at most


class Game:
    """The one game running on the screen (a new one stops the old)."""

    def __init__(self):
        self.proc = None
        self.name = None
        self.lock = threading.Lock()

    def start(self, name):
        if name not in ARCADE_GAMES:
            raise Fault("NOT_ALLOWED", f"{name} is not one of the games")
        with self.lock:
            self._stop()
            os.makedirs(os.path.join(GAME_DIR, name), exist_ok=True)
            env = {"PATH": "/usr/games:/usr/bin:/bin", "HOME": os.path.join(GAME_DIR, name), "LANG": "C.UTF-8",
                   **DISPLAY, **GAME_ENV}
            self.proc = subprocess.Popen(ARCADE_GAMES[name], cwd=os.path.join(GAME_DIR, name), env=env,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, start_new_session=True,
                                         preexec_fn=lambda: _game_limits())
            self.name = name
        return {"game": name, "pid": self.proc.pid}

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def _stop(self):
        if self.proc is not None:
            _kill_group(self.proc.pid)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        self.proc, self.name = None, None

    def stop(self):
        with self.lock:
            was = self.name
            self._stop()
        return {"stopped": was}

    def status(self):
        return {"game": self.name if self.running() else None,
                "exited": self.proc.returncode if self.proc is not None and not self.running() else None}


def _game_limits():
    for limit, value in ((resource.RLIMIT_NPROC, 256), (resource.RLIMIT_FSIZE, 64 << 20)):
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):
            pass


GAME = Game()


def shrink(data, width, height, bpl, step):
    """32-bit BGRX rows (X's ZPixmap on a little-endian 24-bit screen) to packed RGB, every ``step``-th pixel of
    every ``step``-th row. Slices only, so it costs about a millisecond for 1024x768 at step 4."""
    w, h = width // step, height // step
    out = bytearray(w * h * 3)
    view = memoryview(out)
    for j in range(h):
        start = j * step * bpl
        row = data[start:start + w * step * 4]
        seg = view[j * w * 3:(j + 1) * w * 3]
        seg[0::3] = row[2::4 * step]
        seg[1::3] = row[1::4 * step]
        seg[2::3] = row[0::4 * step]
    return bytes(out), w, h


class XScreen:
    """The X server through ctypes: XGetImage for frames, XTest for keys. Opened on first use."""

    def __init__(self):
        import ctypes
        import ctypes.util

        class Funcs(ctypes.Structure):
            _fields_ = [(n, ctypes.c_void_p) for n in ("create_image",)] + [
                ("destroy_image", ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p))] + [
                (n, ctypes.c_void_p) for n in ("get_pixel", "put_pixel", "sub_image", "add_pixel")]

        class XImage(ctypes.Structure):
            _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
                        ("format", ctypes.c_int), ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
                        ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int),
                        ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int), ("bytes_per_line", ctypes.c_int),
                        ("bits_per_pixel", ctypes.c_int), ("red_mask", ctypes.c_ulong),
                        ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong), ("obdata", ctypes.c_void_p),
                        ("f", Funcs)]

        self.c = ctypes
        self.X = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        self.T = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
        self.X.XOpenDisplay.restype = ctypes.c_void_p
        self.X.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.X.XDefaultRootWindow.restype = ctypes.c_ulong
        self.X.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self.X.XGetImage.restype = ctypes.POINTER(XImage)
        self.X.XGetImage.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                                     ctypes.c_uint, ctypes.c_ulong, ctypes.c_int]
        self.X.XStringToKeysym.restype = ctypes.c_ulong
        self.X.XStringToKeysym.argtypes = [ctypes.c_char_p]
        self.X.XKeysymToKeycode.restype = ctypes.c_ubyte
        self.X.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.X.XFlush.argtypes = [ctypes.c_void_p]
        self.X.XDisplayWidth.argtypes = self.X.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.T.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.d = self.X.XOpenDisplay(DISPLAY["DISPLAY"].encode())
        if not self.d:
            raise Fault("X_FAILED", "cannot open the display")
        self.root = self.X.XDefaultRootWindow(self.d)
        self.size = (self.X.XDisplayWidth(self.d, 0), self.X.XDisplayHeight(self.d, 0))
        self.codes = {}

    def grab(self, step):
        w, h = self.size
        image = self.X.XGetImage(self.d, self.root, 0, 0, w, h, 0xFFFFFFFF, 2)  # AllPlanes, ZPixmap
        if not image:
            raise Fault("X_FAILED", "XGetImage failed")
        try:
            im = image.contents
            if im.bits_per_pixel != 32:
                raise Fault("X_FAILED", f"{im.bits_per_pixel} bits a pixel")
            data = self.c.string_at(im.data, im.bytes_per_line * im.height)
            return shrink(data, im.width, im.height, im.bytes_per_line, step)
        finally:
            image.contents.f.destroy_image(self.c.cast(image, self.c.c_void_p))

    def key(self, name, down):
        code = self.codes.get(name)
        if code is None:
            code = self.codes[name] = self.X.XKeysymToKeycode(self.d, self.X.XStringToKeysym(name.encode()))
        if code:
            self.T.XTestFakeKeyEvent(self.d, code, 1 if down else 0, 0)
            self.X.XFlush(self.d)


X_SCREEN = []   # opened on the first run


def x_screen():
    if not X_SCREEN:
        X_SCREEN.append(XScreen())
    return X_SCREEN[0]


def arcade_keys(reply, allowed):
    """The keys a controller's reply line names: a JSON list of key names, only allowed ones, at most
    ARCADE_HELD. Anything else holds nothing."""
    try:
        keys = json.loads(reply)
    except ValueError:
        return set(), "not a JSON list"
    if not isinstance(keys, list):
        return set(), "not a JSON list"
    bad = [k for k in keys if not isinstance(k, str) or k not in allowed]
    keys = [k for k in keys if isinstance(k, str) and k in allowed]
    return set(keys[:ARCADE_HELD]), (f"not allowed: {', '.join(map(str, bad))[:80]}" if bad else None)


def op_arcade(path, seconds=20, fps=10, keys=None, _screen=None, _clock=time.monotonic, _sleep=time.sleep):
    """Run her controller (a Python file of the world, made by the host: the frame reader, her act(), the loop)
    against the game on the screen for ``seconds``. Each tick: a frame to its stdin (one JSON header line, then
    the RGB bytes), one reply line of keys to hold from its stdout. Keys go down and up as the set changes, and
    all come up at the end. Returns what happened, for her coach (the 9B) to read."""
    full = world_path(path)
    if not full.endswith(".py") or not os.path.isfile(full):
        raise Fault("NOT_FOUND", f"{path} is not a Python file in the world")
    own = _screen is None   # the tests give their own screen, clock and sleep
    if own and not GAME.running():
        raise Fault("NO_GAME", "no game is running")
    clock, sleep = _clock, _sleep
    seconds = max(1.0, min(float(seconds), ARCADE_MAX_SECONDS))
    fps = max(1, min(int(fps), ARCADE_FPS))
    allowed = ARCADE_KEYS if keys is None else frozenset(k for k in keys if k in ARCADE_KEYS)
    screen = x_screen() if own else _screen
    env = {"PATH": "/usr/bin:/bin", "HOME": WORLD, "LANG": "C.UTF-8"}   # no DISPLAY
    proc = subprocess.Popen([PYTHON, "-I", full], cwd=os.path.dirname(full), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True,
                            preexec_fn=lambda: _limits(profile="workshop"))
    held, used, timeline, problems = set(), {}, [], {}
    err = bytearray()
    ticks = late = 0
    started = clock()
    ended = "time"
    last_second = -1

    def drain_err():
        while select.select([proc.stderr], [], [], 0)[0]:
            chunk = os.read(proc.stderr.fileno(), 4096)
            if not chunk:
                break
            err.extend(chunk)
            del err[:-4000]

    try:
        while clock() - started < seconds:
            tick_at = clock()
            if proc.poll() is not None:
                ended = "controller exited"
                break
            if own and not GAME.running():
                ended = "game exited"
                break
            rgb, w, h = screen.grab(ARCADE_STEP)
            header = json.dumps({"tick": ticks, "time": round(tick_at - started, 3), "w": w, "h": h,
                                 "held": sorted(held)}) + "\n"
            try:
                proc.stdin.write(header.encode() + rgb)
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                ended = "controller exited"
                break
            ready = select.select([proc.stdout], [], [], max(0.05, 2.0 / fps))[0]
            drain_err()
            if not ready:
                late += 1
                want = held   # no answer in time: hold what is held
            else:
                line = proc.stdout.readline()
                if not line:
                    ended = "controller exited"
                    break
                want, problem = arcade_keys(line.decode(errors="replace").strip(), allowed)
                if problem:
                    problems[problem] = problems.get(problem, 0) + 1
            for k in sorted(held - want):
                screen.key(k, False)
            for k in sorted(want - held):
                screen.key(k, True)
                used[k] = used.get(k, 0) + 1
            held = set(want)
            ticks += 1
            second = int(tick_at - started)
            if second != last_second:
                last_second = second
                timeline.append({"t": second, "held": sorted(held)})
            rest = 1.0 / fps - (clock() - tick_at)
            if rest > 0:
                sleep(rest)
    finally:
        for k in sorted(held):
            try:
                screen.key(k, False)
            except Exception:  # noqa: BLE001 - the keys must come up; a failure here is reported below
                pass
        _kill_group(proc.pid)
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        try:
            drain_err()
        except (OSError, ValueError):
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
    took = clock() - started
    return {"ticks": ticks, "seconds": round(took, 2), "fps": round(ticks / took, 1) if took else 0.0,
            "late": late, "ended": ended, "keys_used": used, "timeline": timeline[-40:],
            "problems": problems, "stderr": err.decode(errors="replace")[-1500:],
            "game": GAME.status() if own else None}


OPS = {
    "ping": lambda: {"pid": os.getpid(), "uid": os.getuid()},
    "display.capture": SCREEN.capture,
    "hid.key": op_key,
    "hid.type": lambda text: x("xdotool", "type", "--delay", "12", "--", text) and {},
    "hid.move": lambda dx, dy: (x("xdotool", "mousemove_relative", "--", str(int(dx)), str(int(dy))),
                                {"pointer": SCREEN.pointer()})[1],
    "hid.button": lambda: x("xdotool", "click", "1") and {},
    "hid.click": lambda x_, y: (x("xdotool", "mousemove", str(int(x_)), str(int(y)), "click", "1"), {})[1],
    "app.launch": op_launch,
    "fs.read": op_read,
    "fs.write": op_write,
    "fs.list": op_list,
    "fs.mkdir": op_mkdir,
    "fs.sync": lambda: (os.sync(), {})[1],  # 12-13: before a snapshot, so it holds the latest writes
    "py.run": op_run,
    "if.games": op_games,
    "if.start": STORY.start,
    "if.send": STORY.send,
    "if.stop": STORY.stop,
    "chess.play": CHESS.play,
    "chess.review": CHESS.review,
    "game.start": GAME.start,
    "game.stop": GAME.stop,
    "game.status": GAME.status,
    "arcade.run": op_arcade,
}


def serve(conn):
    with conn, conn.makefile("rwb") as stream:
        for line in stream:
            reply = {"id": None}
            try:
                request = json.loads(line)
                reply["id"] = request.get("id")
                params = {k: v for k, v in dict(request.get("params") or {}).items() if not str(k).startswith("_")}
                if request.get("op") == "hid.click":
                    params["x_"] = params.pop("x")
                handler = OPS.get(request.get("op"))
                if handler is None:
                    raise Fault("UNKNOWN_OP", f"unknown op {request.get('op')!r}")
                reply.update(ok=True, value=handler(**params) or {})
            except Fault as fault:
                reply.update(ok=False, code=fault.code, message=str(fault))
            except (TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                reply.update(ok=False, code="BAD_REQUEST", message=f"{type(exc).__name__}: {exc}")
            except Exception as exc:  # a bug in one op must not take the connection down
                reply.update(ok=False, code="AGENT_ERROR", message=f"{type(exc).__name__}: {exc}")
            stream.write((json.dumps(reply) + "\n").encode())
            stream.flush()


def main():
    server = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    server.bind((socket.VMADDR_CID_ANY, PORT))
    server.listen(8)
    while True:
        conn, _ = server.accept()
        threading.Thread(target=serve, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
