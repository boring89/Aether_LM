#!/usr/bin/env python3
"""A local, read-only dashboard of what Aether is seeing and doing (12-11).

    .venv/bin/python scripts/dashboard.py            # http://127.0.0.1:8765

It reads Aether's state files (drives.json, garden.json, the life log, the image catalogue, its drawings) and
asks the daemon for its status, as ``scripts/aether top`` does (``top.collect``): it never writes anything or
changes Aether. It listens on 127.0.0.1 only. The page asks for new state every few seconds. Tabs: what it
sees, its state (the CLI's overview), chess, programs, the text adventure, and (12-16) the world's monitor.

The monitor tab looks at the 3D world as a spectator (read-only, through the world's own key) and has the
user's fixed camera drawn on the G16's Arc iGPU (``mirror.render("monitor", ...)``, through the render-only key).
It is the user's view: nothing of it goes to Aether. Drawn at most every ``MONITOR_EVERY`` seconds, and only
while the tab is open.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aether.config import settings  # noqa: E402
from aether.sight.garden import daylight_at, season_at  # noqa: E402

DATA = Path(settings.DATA_DIR)
DRIVES = DATA / "mind" / "drives.json"
GARDEN = DATA / "mind" / "garden.json"
LIFELOG = DATA / "identity" / "lifelog.jsonl"
IMAGES = Path(settings.IMAGES_DIR)
DRAWINGS = DATA / "drawings"
DRAWING_NAME = re.compile(r"^[A-Za-z0-9_-]{1,80}\.png$")
SOUNDS = Path(settings.SOUNDS_DIR)
MUSIC = DATA / "music"
TUNE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,80}\.(m4a|wav|abc)$")
VIDEOS = Path(settings.VIDEOS_DIR)       # M35
FRAMES = DATA / "video_frames"
ANIMATIONS = DATA / "animations"
FRAME_NAME = re.compile(r"^[A-Za-z0-9_-]{1,90}/[A-Za-z0-9_.-]{1,60}\.jpg$")
ANIMATION_NAME = re.compile(r"^[A-Za-z0-9_-]{1,80}\.mp4$")
KINDS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".m4a": "audio/mp4", ".wav": "audio/wav",
         ".mp4": "video/mp4",
         ".abc": "text/plain; charset=utf-8"}

_last: dict[Path, object] = {}

# 12-16: the world's monitor (the user's camera), read as a spectator and drawn on the G16
import os  # noqa: E402
import threading  # noqa: E402

WORLD_ADDR = os.environ.get("AETHER_WORLD_ADDR", "ssh:aetherworld@192.168.0.249")
WORLD_KEY = os.environ.get("AETHER_WORLD_SSH_KEY", str(Path.home() / ".ssh/aether-world"))
WORLD_HOSTS = os.environ.get("AETHER_WORLD_SSH_KNOWN_HOSTS", str(Path.home() / ".ssh/aether-world.known_hosts"))
RENDER_AT = os.environ.get("AETHER_WORLD_RENDER_AT", "g16")
RENDER_KEY = os.environ.get("AETHER_WORLD_RENDER_SSH_KEY", str(Path.home() / ".ssh/aether-render"))
MONITOR_EVERY = 20.0  # seconds between pictures (one takes about 1-5 s on the Arc)
STATE_EVERY = 5.0


class Monitor:
    """The world as the monitor sees it: the latest state (every few seconds) and the latest picture."""

    def __init__(self, fetch=None, paint=None, clock=time.time):
        self.fetch = fetch or self._fetch
        self.paint = paint or self._paint
        self.clock = clock
        self.lock = threading.Lock()
        self.reply: dict | None = None
        self.reply_at = 0.0
        self.error = ""
        self.png = b""
        self.png_at = 0.0
        self.painting = threading.Lock()

    @staticmethod
    def _fetch() -> dict:
        from aether.world.bridge import WorldBridge, connect
        transport = connect(WORLD_ADDR, WORLD_KEY, WORLD_HOSTS)
        try:
            bridge = WorldBridge(transport, name="dashboard")
            bridge.hello(role="spectator")  # read-only: a spectator cannot act
            return bridge._call("state")
        finally:
            transport.close()

    @staticmethod
    def _paint(reply: dict) -> bytes:
        import tempfile
        from aether.world import mirror
        os.environ.setdefault("AETHER_WORLD_RENDER_SSH_KEY", RENDER_KEY)
        os.environ.setdefault("AETHER_WORLD_RENDER_SSH_KNOWN_HOSTS", WORLD_HOSTS)
        with tempfile.TemporaryDirectory() as tmp:
            out = mirror.render(mirror.MONITOR, reply, Path(tmp) / "monitor.png", at=RENDER_AT, size=(960, 600))
            return out.read_bytes()

    def state(self) -> dict | None:
        with self.lock:
            if self.clock() - self.reply_at >= STATE_EVERY:
                self.reply_at = self.clock()
                try:
                    self.reply, self.error = self.fetch(), ""
                except Exception as exc:  # noqa: BLE001 - the world away is a state, not a crash
                    self.error = str(exc)[:200] or type(exc).__name__
            return self.reply

    def picture(self) -> bytes:
        if self.clock() - self.png_at >= MONITOR_EVERY and self.painting.acquire(blocking=False):
            try:
                reply = self.state()
                if reply is not None:
                    self.png_at = self.clock()
                    try:
                        self.png = self.paint(reply)
                    except Exception as exc:  # noqa: BLE001
                        self.error = f"no picture: {str(exc)[:200]}"
            finally:
                self.painting.release()
        return self.png

    def summary(self) -> dict:
        reply = self.state()
        out = {"error": self.error, "picture_at": self.png_at or None, "every": MONITOR_EVERY}
        if reply is None:
            return out
        body = reply["state"].get("body") or {}
        objects = reply["state"].get("objects") or {}
        holding = body.get("holding")
        look = reply["state"].get("look") or {}
        out.update({
            "time": reply.get("time"), "weather": reply.get("weather"), "in": reply.get("agent") is not None,
            "at": body.get("at"), "facing": body.get("facing"),
            "walking": (body.get("walk") or {}).get("name"),
            "holding": objects.get(holding, {}).get("name") if holding else None,
            "name": look.get("name"), "pronouns": look.get("pronouns"),
            "look": {k: v for k, v in (look.get("parts") or {}).items() if v},
        })
        return out


MONITOR = Monitor()


def read_json(path: Path):
    """The file's JSON; the last good copy if it is being written just now."""
    try:
        _last[path] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return _last.get(path)


def catalogue(image_id: int) -> dict | None:
    try:
        conn = sqlite3.connect(f"file:{IMAGES / 'catalogue.db'}?mode=ro", uri=True, timeout=2)
        try:
            row = conn.execute("SELECT id, file, title, source, license, url, width, height FROM images WHERE id = ?",
                               (int(image_id),)).fetchone()
            count = conn.execute("SELECT count(*), sum(looked IS NOT NULL) FROM images").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    keys = ("id", "file", "title", "source", "license", "url", "width", "height")
    return {**dict(zip(keys, row)), "library": count[0], "looked_at": count[1] or 0}


def _tail(size: int = 120_000) -> list[dict]:
    try:
        with LIFELOG.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - size))
            lines = f.read().decode("utf-8", "replace").splitlines()[1:]
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    return entries


def life(limit: int = 18) -> list[dict]:
    quiet = ("mood", "slept", "awoke", "resumed", "yielded", "memory_checkpoint")  # its own state changes, not things it did
    shown = [e for e in _tail() if e.get("kind") not in quiet][-limit:]
    return [{"time": e.get("time"), "kind": e.get("kind"), "text": describe(e)} for e in shown][::-1]


def describe(entry: dict) -> str:
    d = entry.get("data") or {}
    kind = entry.get("kind")
    if kind == "read":
        return f"讀了《{d.get('title', '')}》" + (f"，想知道：{d['question']}" if d.get("question") else "")
    if kind == "looked":
        return f"看了一張圖《{d.get('title', '')}》"
    if kind == "drew":
        return f"畫了《{d.get('title', '')}》" + ("，重畫了一次" if d.get("revised") else "")
    if kind == "tended":
        return f"照顧花園（第 {d.get('day')} 天）：{'、'.join(d.get('done') or []) or '只是看看'}"
    if kind == "made":
        return f"寫了程式〈{d.get('what', '')}〉，{'跑起來了' if d.get('ok') else '沒跑成功'}"
    if kind == "played":
        game = d.get("game")
        if game == "story":
            return f"玩文字冒險《{d.get('title', '')}》第 {d.get('session')} 回，分數 {d.get('score')}"
        if game == "chess":
            return f"下西洋棋，{d.get('moves')} 步" + (f"，{ {'won': '贏了', 'lost': '輸了', 'drawn': '和棋'}.get(d.get('result'), '') }"
                                                     if d.get("over") else "")
        return f"解謎（{d.get('kind', '')}，難度 {d.get('level')}）：{'答對' if d.get('good') else '答錯'}"
    if kind == "mood":
        return f"心情：{d.get('to', '')}"
    if kind == "mused":
        return "把兩段記憶放在一起想" + (f"：{d['insight']}" if d.get("insight") else "")
    if kind == "quizzed":
        return f"考自己《{d.get('title', '')}》：{'記得' if d.get('right') else '忘了'}"
    if kind in ("goal_set", "goal_reached", "goal_dropped"):
        word = {"goal_set": "新目標", "goal_reached": "達成目標", "goal_dropped": "放下目標"}[kind]
        return f"{word}：{d.get('goal', '')}"
    if kind == "visited":
        return f"{d.get('by', '有人')}來訪"
    if kind == "wrote":
        return f"寫了{ {'letter': '一封信', 'essay': '一篇文章'}.get(d.get('kind'), '東西') }《{d.get('title', '')}》"
    if kind == "sleep":
        return f"睡了一覺，做了 {len(d.get('insights') or [])} 個有想法的夢"
    return kind or ""


_cli: dict = {"at": 0.0, "value": None}


def _remote_model(status: dict) -> dict:
    """M37: the model on another machine, if Aether uses one: where, whether it answers our key, and whether
    the model is loaded (the key stays in this process)."""
    urls = [m.get("model", "") for m in (status.get("model") or {}).get("models") or []]
    remote = next((u for u in urls if not settings.is_local_url(u)), None)
    if not remote:
        return {}
    import urllib.request
    base = remote.split("/v1/")[0]
    request = urllib.request.Request(base + "/props")
    if settings.model_key():
        request.add_header("Authorization", f"Bearer {settings.model_key()}")
    try:
        with urllib.request.urlopen(request, timeout=2) as reply:
            props = json.loads(reply.read() or b"{}")
        up, sleeping = True, props.get("is_sleeping")
    except (OSError, ValueError):
        up, sleeping = False, None
    current = (status.get("model") or {}).get("current") or ""
    return {"remote": base.split("//")[-1], "remote_up": up, "remote_sleeping": sleeping,
            "answering": "remote" if current == remote else "local" if current else ""}


def cli() -> dict:
    """What ``aether top`` shows, as compact data (asked at most every 3 s)."""
    if _cli["value"] is not None and time.time() - _cli["at"] < 3:
        return _cli["value"]
    from aether import top
    d = top.collect(DATA)
    s, inner = d.get("status") or {}, d.get("inner") or {}
    play = inner.get("play") or {}
    makes, quiz = inner.get("makes") or [], inner.get("quiz") or {}
    puzzle, record, story = play.get("puzzle") or {}, play.get("chess_record") or {}, play.get("story") or {}
    game, live = play.get("chess"), True
    if not game:
        game, live = play.get("chess_last"), False
    res, yielding, use = s.get("resources") or {}, s.get("yield") or {}, s.get("model_use") or {}
    last = makes[-1] if makes else None
    value = {
        "down": d.get("down") if s == {} else None,
        "up_hours": s.get("up_hours"), "inbox": s.get("inbox", 0), "paused": d.get("paused") or "",
        "mood": s.get("mood") or {},
        "unhealthy": [n for n, ok in (s.get("healthy") or {}).items() if not ok],
        "quarantined": list(s.get("quarantined") or {}),
        "machine": {"rss_mb": res.get("rss_mb"), "threads": res.get("threads"), "model_up": d.get("model_up"),
                    "model_sleeping": d.get("model_sleeping"), "model_gb": d.get("model_gb"),
                    "gpu": yielding.get("gpu"), "yielding": bool(yielding.get("yielding")),
                    "swap_gb": d.get("swap_gb"), "vm_up": d.get("vm_up"), "leaks": len(s.get("leaks") or []),
                    "vm_host": d.get("vm_host"),  # 12-13: from the daemon's VM component; "local" on the Mac
                    **_remote_model(s)},
        "model_use": {"busy": use.get("busy_share", 0), "hours": use.get("hours", 0), "calls": use.get("calls", 0),
                      "by": {k: v.get("calls", 0) for k, v in (use.get("by") or {}).items()}},
        "next": sorted(({"what": r.get("what"), "at": r.get("at"), "why": r.get("why")}
                        for r in s.get("outlook") or []), key=lambda r: r["at"] or 9e18),
        "goals": s.get("goals") or [],
        "lately": [{"time": t, "text": w} for t, w in (inner.get("doings") or [])[-8:]][::-1],
        "totals": {"programs": [sum(1 for m in makes if m.get("ok")), len(makes)],
                   "puzzles": [puzzle.get("won", 0), puzzle.get("lost", 0), puzzle.get("level", 1)],
                   "chess": [record.get("won", 0), record.get("lost", 0), record.get("drawn", 0), record.get("skill", 0)],
                   "story": [story.get("game"), story.get("sessions", 0)],
                   "quiz": [quiz.get("right", 0), quiz.get("asked", 0)],
                   "readings_24h": len(inner.get("read_times") or []), "writings": len(inner.get("writings") or []),
                   "shelves": len(inner.get("shelves") or {})},
        "subconscious": s.get("subconscious") or {},
        "talk": [{"who": role, "text": content[:1500]} for role, content in d.get("talk") or []],
        "warnings": [line[11:19] + " " + line[24:].replace("WARNING ", "").replace("aether.", "")[:300]
                     for line in d.get("warnings") or []][::-1],
        "chess": None if not game else {
            "live": live, "color": game.get("color"), "result": game.get("result"), "moves": game.get("moves") or [],
            "board": game.get("board") or "", "second_thoughts": game.get("second_thoughts", 0),
            "thoughts": (game.get("thoughts") or [])[-12:][::-1], "lessons": (play.get("chess_lessons") or [])[-3:]},
        "program": None if not last else {
            **{k: last.get(k) for k in ("file", "what", "reading", "ok", "tests", "note", "next", "kept")},
            "code": last.get("code") or "", "output": last.get("output") or "", "time": last.get("time"),
            "earlier": [{k: m.get(k) for k in ("file", "what", "ok")} for m in makes[-6:-1][::-1]]},
        "story": {"game": story.get("game"), "sessions": story.get("sessions", 0), "score": story.get("score"),
                  "ended": story.get("ended"), "set_aside": story.get("set_aside"), "paused": story.get("paused"),
                  "notes": story.get("notes") or "", "transcript": story.get("transcript") or [],
                  "before": [{k: x.get(k) for k in ("game", "sessions", "score", "set_aside")}
                             for x in (play.get("stories") or [])[-6:]],
                  "shelf": sorted((play.get("shelf") or {}).keys())},
    }
    _cli.update(at=time.time(), value=value)
    return value


def sound(sound_id: int) -> dict | None:
    """A sound of the library (M31), read-only."""
    try:
        conn = sqlite3.connect(f"file:{SOUNDS / 'catalogue.db'}?mode=ro", uri=True, timeout=2)
        try:
            row = conn.execute("SELECT id, file, title, description, source, license, duration FROM sounds WHERE id = ?",
                               (int(sound_id),)).fetchone()
            count = conn.execute("SELECT count(*), count(heard) FROM sounds").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    keys = ("id", "file", "title", "description", "source", "license", "duration")
    return {**dict(zip(keys, row)), "library": count[0], "heard_of": count[1]}


def knowledge() -> dict | None:
    """The best-connected part of the knowledge map (M31), opened read-only."""
    path = DATA / "mind" / "knowledge.db"
    if not path.exists():
        return None
    from aether.knowledge.store import KnowledgeMap
    try:
        known = KnowledgeMap(path, readonly=True)
        try:
            return {**known.graph(70), **known.stats()}
        finally:
            known.close()
    except sqlite3.Error:
        return None


def memoir(drives: dict) -> dict:
    """Its life story (M31): the précis and the chapters as written."""
    path = DATA / "notebook" / "自傳.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    memo = drives.get("memoir") or {}
    return {"precis": memo.get("precis", ""), "chapters": memo.get("chapters", 0), "text": text[-20000:]}


def hearing(drives: dict) -> dict:
    heard = dict(drives.get("hearing") or {})
    if heard.get("id") is not None:
        heard["sound"] = sound(heard["id"])
    library = None
    try:
        conn = sqlite3.connect(f"file:{SOUNDS / 'catalogue.db'}?mode=ro", uri=True, timeout=2)
        try:
            library = conn.execute("SELECT count(*), count(heard) FROM sounds").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    return {"now": heard, "tunes": (drives.get("tunes") or [])[-10:][::-1],
            "library": {"sounds": library[0], "heard": library[1]} if library else None}


def video(video_id: int) -> dict | None:
    """A video of the library (M35), read-only."""
    try:
        conn = sqlite3.connect(f"file:{VIDEOS / 'videos.db'}?mode=ro", uri=True, timeout=2)
        try:
            row = conn.execute("SELECT id, file, title, description, source, license, url, duration FROM videos "
                               "WHERE id = ?", (int(video_id),)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return dict(zip(("id", "file", "title", "description", "source", "license", "url", "duration"), row)) if row else None


def watching(drives: dict) -> dict:
    now = dict(drives.get("watching") or {})
    if now.get("id") is not None:
        now["video"] = video(now["id"])
    library = None
    try:
        conn = sqlite3.connect(f"file:{VIDEOS / 'videos.db'}?mode=ro", uri=True, timeout=2)
        try:
            library = conn.execute("SELECT count(*), count(watched) FROM videos").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    films = [f for f in ((drives.get("lab") or {}).get("found") or []) if f.get("animation")][-6:][::-1]
    return {"now": now, "library": {"videos": library[0], "watched": library[1]} if library else None,
            "films": [{"time": f["time"], "setup": f["setup"], "animation": f["animation"], "watched": f.get("watched", "")}
                      for f in films]}


def lab(drives: dict) -> dict:
    notebook = drives.get("lab") or {}
    return {"count": notebook.get("count", 0), "found": (notebook.get("found") or [])[-8:][::-1],
            "error": notebook.get("error") or []}


def state() -> dict:
    drives = read_json(DRIVES) or {}
    garden = read_json(GARDEN) or {}
    seeing = dict(drives.get("seeing") or {})
    if seeing.get("id") is None:  # a look from before the dashboard: the life log has its picture
        last = next((e for e in reversed(_tail()) if e.get("kind") == "looked"), None)
        if last:
            seeing = {"time": last["time"], "id": last["data"].get("id"), "looking": False}
    if seeing.get("id") is not None:
        seeing["picture"] = catalogue(seeing["id"])
    drawings = sorted(DRAWINGS.glob("*.png")) if DRAWINGS.is_dir() else []
    doings = drives.get("doings") or []
    return {
        "now": time.time(),
        "mood": drives.get("mood", ""),
        "asleep": bool(drives.get("asleep")),
        "doing": {"time": doings[-1][0], "text": doings[-1][1]} if doings else None,
        "goals": [g.get("text") for g in drives.get("goals") or [] if g.get("status") == "open"],
        "seeing": seeing,
        "drawing": drawings[-1].name if drawings else None,
        "garden": {"day": garden.get("steps", 0) // 4, "weather": garden.get("weather", ""),
                   "season": season_at(time.time()), "daylight": daylight_at(time.time()),
                   "beds": [{k: b.get(k) for k in ("stage", "species", "water", "weeds", "health")}
                            for b in garden.get("beds") or []]},
        "life": life(),
        "cli": cli(),
        "knowledge": knowledge(),
        "memoir": memoir(drives),
        "hearing": hearing(drives),
        "watching": watching(drives),
        "lab": lab(drives),
    }


PAGE = r"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><title>Aether</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { color-scheme: dark; --bg:#111417; --card:#1a1f24; --line:#2a3138; --text:#e6e9ec; --dim:#8b949e;
          --accent:#e3b341; --box:#f0883e; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font:15px/1.6 -apple-system, "PingFang TC", sans-serif; }
  header { display:flex; gap:16px; align-items:baseline; padding:14px 22px; border-bottom:1px solid var(--line); }
  header h1 { font-size:17px; margin:0; font-weight:600; }
  header .mood { color:var(--accent); }
  header .doing { color:var(--dim); flex:1; text-align:right; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
  main { display:grid; grid-template-columns: minmax(0, 3fr) minmax(300px, 2fr); gap:18px; padding:18px 22px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; }
  .card h2 { font-size:13px; font-weight:600; letter-spacing:.04em; color:var(--dim); margin:0 0 10px; }
  .frame { position:relative; display:inline-block; max-width:100%; }
  .frame img { display:block; max-width:100%; max-height:62vh; border-radius:6px; }
  .frame .box { position:absolute; border:2px solid var(--box); border-radius:4px; box-shadow:0 0 0 9999px rgba(0,0,0,.0); }
  .frame .box span { position:absolute; top:-22px; left:-2px; background:var(--box); color:#111; font-size:12px; padding:0 6px; border-radius:3px; }
  .title { font-weight:600; margin:10px 0 2px; }
  .credit { color:var(--dim); font-size:12px; }
  .labels { display:flex; flex-wrap:wrap; gap:6px; margin:10px 0; }
  .labels span { border:1px solid var(--line); border-radius:999px; padding:1px 10px; font-size:13px; color:var(--dim); }
  .said { margin:8px 0; }
  .said b { color:var(--dim); font-weight:500; font-size:13px; display:block; }
  .looking { color:var(--accent); }
  .side { display:flex; flex-direction:column; gap:18px; }
  .garden { display:grid; grid-template-columns:repeat(6, 1fr); gap:6px; }
  .bed { aspect-ratio:1; border-radius:6px; background:#2b2118; display:flex; align-items:flex-end; justify-content:center;
         font-size:11px; color:#d8c9b5; padding:3px; text-align:center; position:relative; overflow:hidden; }
  .bed .water { position:absolute; left:0; bottom:0; height:4px; background:#3b82c4; }
  .drawing img { max-width:100%; border-radius:6px; border:1px solid var(--line); }
  ol { list-style:none; padding:0; margin:0; }
  li { padding:6px 0; border-top:1px solid var(--line); font-size:14px; }
  li:first-child { border-top:0; }
  li time { color:var(--dim); font-variant-numeric:tabular-nums; margin-right:8px; }
  .empty { color:var(--dim); }
  nav { display:flex; gap:4px; padding:8px 22px 0; border-bottom:1px solid var(--line); }
  nav a { color:var(--dim); text-decoration:none; padding:8px 14px; border-radius:8px 8px 0 0; font-size:14px; }
  nav a.on { color:var(--text); background:var(--card); border:1px solid var(--line); border-bottom-color:var(--card); margin-bottom:-1px; }
  .tab { display:none; } .tab.on { display:grid; }
  .wide { grid-template-columns: 1fr 1fr; }
  pre { margin:0; font:13px/1.5 ui-monospace, "SF Mono", Menlo, monospace; white-space:pre-wrap; color:var(--text); }
  pre.code { counter-reset: line; } pre.code span { display:block; } pre.code span::before { counter-increment: line; content: counter(line); display:inline-block; width:3em; color:var(--dim); text-align:right; margin-right:1em; }
  pre.board { font-size:18px; line-height:1.25; letter-spacing:.15em; }
  .kv { display:grid; grid-template-columns: max-content 1fr; gap:4px 14px; font-size:14px; }
  .kv dt { color:var(--dim); } .kv dd { margin:0; }
  .bar { display:inline-block; vertical-align:middle; width:140px; height:7px; background:var(--line); border-radius:4px; overflow:hidden; margin-left:8px; }
  .bar i { display:block; height:100%; background:var(--accent); }
  .warn { color:#f0883e; } .good { color:#56d364; } .dim { color:var(--dim); }
  .loud { display:flex; align-items:flex-end; gap:2px; height:62px; } .loud i { width:8px; background:#3b82c4; border-radius:2px; }
  .frames { display:flex; gap:6px; overflow-x:auto; margin:8px 0; } .frames figure { margin:0; } .frames img { height:90px; border-radius:4px; display:block; } .frames figcaption { font-size:12px; color:#8a94a6; text-align:center; }
  details pre { margin-top:6px; }
  #graph text { fill: var(--text); font-size: 12px; pointer-events: none; }
  #graph line { stroke: #3a434c; } #graph circle { cursor: pointer; }
  #memoir-text h2 { color: var(--accent); font-size: 16px; margin: 18px 0 6px; }
  .talk p { margin:6px 0; } .talk b { color:var(--dim); font-weight:500; margin-right:6px; }
  #tab-world { grid-template-columns: 3fr 1fr; }
  @media (max-width: 900px) { main, .wide, #tab-world { grid-template-columns: 1fr; } }
</style></head>
<body>
<header><h1>Aether</h1><span class="mood" id="mood"></span><span class="doing" id="doing"></span></header>
<nav id="tabs"><a href="#see">看見</a><a href="#state">狀態</a><a href="#chess">西洋棋</a><a href="#programs">程式</a><a href="#story">文字冒險</a><a href="#hear">聽</a><a href="#watch">影片</a><a href="#lab">實驗</a><a href="#map">知識地圖</a><a href="#memoir">自傳</a><a href="#world">世界監視器</a></nav>
<main class="tab wide" id="tab-world">
  <section class="card"><h2>監視器（只有你看得到）</h2><div id="world-pic" class="empty">畫面還沒來（第一張要幾秒）。</div>
    <div id="world-when" class="credit"></div></section>
  <div class="side"><section class="card"><h2>世界</h2><div id="world-info" class="empty">讀取中…</div></section></div>
</main>
<main class="tab" id="tab-see">
  <section class="card" id="seeing"><h2>正在看</h2><div class="empty">還沒看過圖。</div></section>
  <div class="side">
    <section class="card"><h2>花園</h2><div id="garden-meta" class="credit"></div><div class="garden" id="garden"></div></section>
    <section class="card drawing"><h2>最近的畫</h2><div id="drawing" class="empty">還沒畫過。</div></section>
    <section class="card"><h2>最近做的事</h2><ol id="life"></ol></section>
  </div>
</main>
<main class="tab wide" id="tab-state">
  <div class="side">
    <section class="card"><h2>概況</h2><div id="overview"></div></section>
    <section class="card"><h2>機器</h2><div id="machine"></div></section>
    <section class="card"><h2>累計</h2><div id="totals"></div></section>
  </div>
  <div class="side">
    <section class="card"><h2>接下來</h2><ol id="next"></ol><div id="goals" class="dim"></div></section>
    <section class="card"><h2>它自己的紀錄</h2><ol id="lately"></ol></section>
    <section class="card talk"><h2>最後的對話</h2><div id="talk" class="empty">還沒有。</div></section>
    <section class="card"><h2>警告（daemon.log）</h2><ol id="warnings"></ol></section>
  </div>
</main>
<main class="tab wide" id="tab-chess">
  <section class="card"><h2 id="chess-title">西洋棋</h2><pre class="board" id="board"></pre><div id="chess-meta" class="credit"></div><pre id="moves" class="dim" style="margin-top:10px"></pre></section>
  <div class="side"><section class="card"><h2>它每一步的想法</h2><ol id="thoughts"></ol></section>
    <section class="card"><h2>學到的教訓</h2><ol id="lessons"></ol></section></div>
</main>
<main class="tab wide" id="tab-programs">
  <section class="card"><h2 id="prog-title">程式</h2><pre class="code" id="code"></pre></section>
  <div class="side"><section class="card"><h2>它說</h2><div id="prog-note"></div></section>
    <section class="card"><h2>輸出</h2><pre id="output" class="dim"></pre></section>
    <section class="card"><h2>之前寫的</h2><ol id="earlier"></ol></section></div>
</main>
<main class="tab wide" id="tab-hear">
  <section class="card"><h2 id="hear-title">正在聽</h2><div id="hear-now" class="empty">還沒聽過聲音。</div></section>
  <section class="card"><h2>它寫的曲子</h2><ol id="tunes"></ol></section>
</main>
<main class="tab wide" id="tab-watch">
  <section class="card"><h2 id="watch-title">正在看的影片</h2><div id="watch-now" class="empty">還沒看過影片。</div></section>
  <section class="card"><h2>看著自己的實驗動起來</h2><ol id="films"></ol></section>
</main>
<main class="tab wide" id="tab-lab">
  <section class="card"><h2 id="lab-title">實驗</h2><div id="lab-now" class="empty">還沒做過實驗。</div></section>
  <section class="card"><h2>實驗筆記</h2><ol id="lab-book"></ol></section>
</main>
<main class="tab" id="tab-map">
  <section class="card"><h2 id="map-title">知識地圖</h2><svg id="graph" width="100%" height="640"></svg>
    <div class="credit">它睡覺時把讀過、看過、做過的東西整理成概念和連結。點一個概念看它連到哪裡。</div><div id="map-pick"></div></section>
</main>
<main class="tab" id="tab-memoir">
  <section class="card"><h2>它寫的自傳</h2><p id="precis" class="said"></p><div id="memoir-text" class="said"></div></section>
</main>
<main class="tab wide" id="tab-story">
  <section class="card"><h2 id="story-title">文字冒險</h2><div id="story-log"></div></section>
  <div class="side"><section class="card"><h2>它的筆記</h2><pre id="story-notes"></pre></section>
    <section class="card"><h2>玩過、收起來的</h2><div id="story-before" class="dim"></div></section></div>
</main>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const clock = t => { const d = new Date(t * 1000); return d.toLocaleString("zh-TW", {month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false}); };
const ago = (now, t) => { const m = Math.round((now - t) / 60); return m < 1 ? "剛剛" : m < 60 ? `${m} 分鐘前` : `${Math.round(m/60)} 小時前`; };
const STAGE = {empty:"", seed:"種子", sprout:"發芽", flowering:"開花", seeding:"結籽", dead:"枯死"};
let shown = "";
const WHAT = {"reading":"讀書","making":"寫程式","muse":"沉思","look":"看圖","sleep":"睡覺","quiz":"自我測驗","tend":"照顧花園",
              "draw":"畫畫","letter":"寫信","essay":"寫文章","play (story)":"玩文字冒險","play (chess)":"下西洋棋","play (puzzle)":"解謎"};
const until = (now, t) => { if (!t) return "-"; const m = Math.round((t - now) / 60); return m <= 0 ? "現在" : m < 60 ? `${m} 分鐘後` : `${(m/60).toFixed(1)} 小時後`; };
const bar = v => `<span class="bar"><i style="width:${Math.max(0, Math.min(1, v || 0)) * 100}%"></i></span>`;
const list = (id, items) => { $(id).innerHTML = items.length ? items.join("") : '<li class="dim">（沒有）</li>'; };

function showTab() {
  const name = (location.hash || "#see").slice(1);
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("on", t.id === "tab-" + name));
  document.querySelectorAll("#tabs a").forEach(a => a.classList.toggle("on", a.getAttribute("href") === "#" + name));
}
window.addEventListener("hashchange", showTab); showTab();

function renderCli(c, now) {
  if (!c) return;
  const m = c.machine, u = c.model_use, t = c.totals;
  $("overview").innerHTML = `<dl class="kv">
    <dt>狀態</dt><dd>${c.down ? `<span class="warn">沒有回應：${esc(c.down)}</span>` : c.paused ? "暫停：" + esc(c.paused) : "醒著"}，已執行 ${(c.up_hours || 0).toFixed(1)} 小時</dd>
    <dt>心情</dt><dd>${esc(c.mood.label || "")}</dd>
    <dt>愉快</dt><dd>${bar(((c.mood.valence || 0) + 1) / 2)}</dd>
    <dt>激動</dt><dd>${bar(c.mood.arousal)}</dd>
    <dt>待讀的信</dt><dd>${c.inbox}</dd>
    <dt>元件</dt><dd>${c.unhealthy.length || c.quarantined.length ? `<span class="warn">不健康：${esc(c.unhealthy.join("、") || "-")}；隔離：${esc(c.quarantined.join("、") || "-")}</span>` : '<span class="good">全部健康</span>'}</dd></dl>`;
  const local = !m.model_up ? (m.remote ? "停用中" : '<span class="warn">連不上</span>') : m.model_sleeping ? "閒置卸載" : "已載入";
  const model = !m.remote ? `${local}，${(m.model_gb || 0).toFixed(2)} GB`
    : `G16（${esc(m.remote)}）${!m.remote_up ? '<span class="warn">連不上</span>' : m.remote_sleeping ? "閒置卸載" : "已載入"}`
      + `${m.answering === "local" ? '，<span class="warn">目前由 Mac 回答</span>' : ""}；Mac 備援${local}${m.model_up ? `，${(m.model_gb || 0).toFixed(2)} GB` : ""}`;
  $("machine").innerHTML = `<dl class="kv">
    <dt>daemon</dt><dd>${(m.rss_mb || 0).toFixed(0)} MB，${m.threads || 0} 個執行緒</dd>
    <dt>模型伺服器</dt><dd>${model}</dd>
    <dt>GPU</dt><dd>${m.gpu == null ? "-" : Math.round(m.gpu) + "%"}${m.yielding ? '　<span class="warn">（讓出給你的 GPU）</span>' : ""}</dd>
    <dt>swap</dt><dd class="${m.swap_gb > 6 ? "warn" : ""}">${m.swap_gb == null ? "?" : m.swap_gb.toFixed(1) + " GB"}</dd>
    <dt>虛擬機</dt><dd>${m.vm_up ? "開著" : "休息中"}${m.vm_up && m.vm_host && !["local", "none"].includes(m.vm_host) ? `（${esc(m.vm_host.split("@").pop())}）` : ""}</dd>
    <dt>洩漏</dt><dd>${m.leaks}</dd>
    <dt>模型忙碌</dt><dd>${Math.round(u.busy * 100)}%（${u.hours.toFixed(1)} 小時內 ${u.calls} 次：${Object.entries(u.by).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${esc(k)} ${v}`).join("、") || "-"}）</dd></dl>`;
  const sub = c.subconscious || {}, best = sub.best || {}, rnd = sub.random || {};
  $("totals").innerHTML = `<dl class="kv">
    <dt>程式</dt><dd>${t.programs[0]}/${t.programs[1]} 跑成功</dd>
    <dt>解謎</dt><dd>${t.puzzles[0]} 對 ${t.puzzles[1]} 錯（難度 ${t.puzzles[2]}）</dd>
    <dt>西洋棋</dt><dd>${t.chess[0]} 勝 ${t.chess[1]} 敗 ${t.chess[2]} 和（引擎等級 ${t.chess[3]}）</dd>
    <dt>文字冒險</dt><dd>${esc(t.story[0] || "-")} 第 ${t.story[1]} 回</dd>
    <dt>測驗</dt><dd>記得 ${t.quiz[0]}/${t.quiz[1]}</dd>
    <dt>閱讀</dt><dd>24 小時內 ${t.readings_24h} 次，書架 ${t.shelves} 個</dd>
    <dt>寫作</dt><dd>${t.writings} 篇</dd>
    <dt>潛意識</dt><dd>${sub.incubating ?? 0} 對在醞釀，掃過 ${sub.scans ?? 0} 次；連結 ${best.fruitful ?? 0}/${best.mused ?? 0}（挑選）、${rnd.fruitful ?? 0}/${rnd.mused ?? 0}（隨機）</dd></dl>`;
  list("next", c.next.map(r => `<li><time>${until(now, r.at)}</time>${esc(WHAT[r.what] || r.what)}${r.why ? ` <span class="dim">（${esc(r.why)}）</span>` : ""}</li>`));
  $("goals").innerHTML = c.goals.map(g => `目標：${esc(g)}`).join("<br>");
  list("lately", c.lately.map(e => `<li><time>${ago(now, e.time)}</time>${esc(e.text)}</li>`));
  $("talk").innerHTML = c.talk.length ? c.talk.map(x => `<p><b>${x.who === "user" ? "你" : "Aether"}</b>${esc(x.text)}</p>`).join("") : "還沒有。";
  list("warnings", c.warnings.map(w => `<li class="warn">${esc(w)}</li>`));

  const g = c.chess;
  if (g) {
    $("chess-title").textContent = g.live ? `西洋棋：進行中，它執${g.color === "white" ? "白" : "黑"}` : `西洋棋：上一盤${{won: "贏了", lost: "輸了", drawn: "和棋"}[g.result] || ""}`;
    $("board").textContent = g.board || "（下一步起會畫出棋盤）";
    $("chess-meta").textContent = `${g.moves.length} 步（第 ${Math.floor(g.moves.length / 2) + 1} 回合）` + (g.second_thoughts ? `，改變主意 ${g.second_thoughts} 次` : "");
    const pairs = []; for (let i = 0; i < g.moves.length; i += 2) pairs.push(`${i / 2 + 1}.${g.moves.slice(i, i + 2).join(" ")}`);
    $("moves").textContent = pairs.join("  ");
    list("thoughts", g.thoughts.map(x => `<li class="${x.drop >= 100 ? "warn" : ""}"><time>第 ${x.ply} 步</time><b>${esc(x.move)}</b>　${esc(x.think || "")}${x.warned ? "　⚠ 被提醒過" : ""}${x.drop >= 100 ? `　（送掉約 ${(x.drop / 100).toFixed(1)} 兵）` : ""}</li>`));
    list("lessons", g.lessons.map(l => `<li>${esc(l)}</li>`));
  }
  const p = c.program;
  if (p) {
    $("prog-title").innerHTML = `${esc(p.file)}：${esc(p.what)} <span class="${p.ok ? "good" : "warn"}">${p.ok ? "跑成功" : "失敗"}</span>`;
    $("code").innerHTML = (p.code || "（沒有保存程式碼）").split("\n").map(l => `<span>${esc(l) || " "}</span>`).join("");
    $("prog-note").innerHTML = `<div class="dim">讀了《${esc(p.reading)}》之後寫的${p.tests ? `，自己的測試 ${p.tests[0]}/${p.tests[1]}` : ""}</div><p>${esc(p.note || "")}</p>${p.next ? `<p class="dim">下次想試：${esc(p.next)}</p>` : ""}`;
    $("output").textContent = p.output || "（沒有輸出）";
    list("earlier", p.earlier.map(e => `<li><b>${esc(e.file)}</b>　${esc(e.what)} <span class="${e.ok ? "good" : "warn"}">${e.ok ? "✓" : "✗"}</span></li>`));
  }
  const st = c.story;
  if (st && st.game) {
    const state = st.set_aside ? "（卡住，放下了）" : st.paused ? "（收起來了，之後再回來）" : st.ended ? "（結束了）" : "";
    $("story-title").textContent = `${st.game.replace(/\.z\d$/, "")}：第 ${st.sessions} 回，分數 ${st.score ?? "-"} ${state}`;
    $("story-log").innerHTML = st.transcript.length ? st.transcript.map(e => { const [cmd, ...rest] = e.split("\n");
        return `<p><b class="good">${esc(cmd)}</b><br><span class="dim">${esc(rest.join(" "))}</span></p>`; }).join("") : '<span class="dim">（這一回還沒有記錄）</span>';
    $("story-notes").textContent = st.notes || "（還沒有筆記）";
    $("story-before").innerHTML = [...st.before.map(b => `${esc(b.game)} ×${b.sessions}${b.set_aside ? "（卡住放下）" : ""}`),
                                    ...st.shelf.map(g => `${esc(g)}（收起來，會再回來）`)].join("<br>") || "（還沒有）";
  }
}

function render(s) {
  $("mood").textContent = s.asleep ? "睡著了" : s.mood;
  $("doing").textContent = s.doing ? `${ago(s.now, s.doing.time)}：${s.doing.text}` : "";
  const v = s.seeing, p = v && v.picture;
  if (p) {
    const key = `${p.id}|${v.looking}|${v.note || ""}`;
    if (key !== shown) {
      shown = key;
      const boxes = (v.boxes || []).map((b, i) =>
        `<div class="box" style="left:${b.x*100}%;top:${b.y*100}%;width:${b.w*100}%;height:${b.h*100}%"><span>${i ? "物件" : "目光"}</span></div>`).join("");
      const labels = (v.labels || []).map(([l, c]) => `<span>${esc(l)} ${Math.round(c * 100)}%</span>`).join("");
      $("seeing").innerHTML = `<h2>${v.looking ? '<span class="looking">正在看…</span>' : `看過（${ago(s.now, v.time)}）`}</h2>
        <div class="frame"><img src="/image/${p.id}" alt="">${boxes}</div>
        <div class="title">${esc(p.title)}</div>
        <div class="credit">${esc(p.license)} · ${esc(p.source)} · 圖庫 ${p.library} 張，看過 ${p.looked_at} 張</div>
        <div class="labels">${labels}</div>
        ${v.glance ? `<div class="said"><b>第一眼</b>${esc(v.glance)}</div>` : ""}
        ${(v.closer || []).map((c, i) => `<div class="said"><b>${i ? "看物件" : "看目光停的地方"}</b>${esc(c)}</div>`).join("")}
        ${v.note ? `<div class="said"><b>它的感想</b>${esc(v.note)}</div>` : ""}`;
    }
  }
  const g = s.garden;
  const SEASON = {spring: "春天", summer: "夏天", autumn: "秋天", winter: "冬天"};
  $("garden-meta").textContent = g.beds.length ? `第 ${g.day} 天 · ${SEASON[g.season] || ""} · ${g.weather} · 白天 ${g.daylight} 小時` : "";
  $("garden").innerHTML = g.beds.map(b => `<div class="bed" title="${esc(b.species)} 健康 ${Math.round((b.health||0)*100)}%">
      ${esc(STAGE[b.stage] ?? b.stage)}${b.species ? "<br>" + esc(b.species) : ""}<div class="water" style="width:${Math.round((b.water||0)*100)}%"></div></div>`).join("");
  if (s.drawing) $("drawing").innerHTML = `<img src="/drawing/${encodeURIComponent(s.drawing)}" alt="">`;
  $("life").innerHTML = s.life.map(e => `<li><time>${clock(e.time)}</time>${esc(e.text)}</li>`).join("");
  renderCli(s.cli, s.now);
  renderMap(s.knowledge);
  renderHearing(s.hearing, s.now);
  renderWatching(s.watching, s.now);
  renderLab(s.lab, s.now);
  const m = s.memoir;
  $("precis").innerHTML = m.precis ? `<b>到目前為止</b>${esc(m.precis)}` : "";
  $("memoir-text").innerHTML = m.text ? esc(m.text).replace(/^## (.+)$/gm, "<h2>$1</h2>").replace(/^# .+$/m, "").replace(/\n\n/g, "<br><br>")
                                      : '<span class="dim">第一章會在它活了三天後的某次睡眠裡寫成，之後每週一章。</span>';
}

let heardKey = "", labKey = "";
function renderHearing(h, now) {
  if (!h) return;
  const lib = h.library;
  $("hear-title").textContent = lib ? `正在聽（聲音庫 ${lib.sounds} 段，聽過 ${lib.heard} 段）` : "正在聽（聲音庫還沒準備好）";
  const v = h.now || {}, key = `${v.id}|${v.tune}|${v.listening}|${v.note || ""}`;
  if (key !== heardKey && (v.id != null || v.tune)) {
    heardKey = key;
    const src = v.tune ? `/tune/${encodeURIComponent(v.tune)}` : `/sound/${v.id}`;
    const snd = v.sound || {};
    const bars = (v.loudness || []).map(x => `<i style="height:${Math.max(2, Math.round(x * 60))}px"></i>`).join("");
    $("hear-now").innerHTML = `<div class="title">${esc(v.tune ? "自己寫的《" + v.title + "》" : (snd.title || v.title))}
        ${v.listening ? '<span class="looking">正在聽…</span>' : `<span class="dim">（${ago(now, v.time)}）</span>`}</div>
      ${snd.license ? `<div class="credit">${esc(snd.license)} · ${esc(snd.source)}</div>` : ""}
      <audio controls preload="none" src="${src}" style="width:100%;margin:10px 0"></audio>
      <div class="loud">${bars}</div>
      <div class="labels">${(v.labels || []).map(([l, c]) => `<span>${esc(l)} ${Math.round(c * 100)}%</span>`).join("")}</div>
      ${(v.timeline || []).length ? `<div class="credit">${v.timeline.map(t => `${Math.round(t.start)}–${Math.round(t.end)} 秒 ${esc(t.label)}`).join("　")}</div>` : ""}
      ${v.facts ? `<div class="said"><b>這首曲子</b>${esc(v.facts)}</div>` : ""}
      ${v.note ? `<div class="said"><b>它的感想</b>${esc(v.note)}</div>` : ""}
      ${v.abc ? `<details><summary class="dim">ABC 樂譜</summary><pre>${esc(v.abc)}</pre></details>` : ""}`;
  }
  list("tunes", h.tunes.map(t => `<li><time>${clock(t.time)}</time><b>${esc(t.title)}</b> <span class="dim">${esc(t.key || "")}，${Math.round(t.seconds || 0)} 秒${t.revised ? "，聽過後改寫" : ""}</span>
      <audio controls preload="none" src="/tune/${encodeURIComponent(t.tune)}" style="width:100%;height:32px"></audio></li>`));
}

let watchKey = "";
function renderWatching(w, now) {
  if (!w) return;
  const lib = w.library;
  $("watch-title").textContent = lib ? `正在看的影片（影片庫 ${lib.videos} 段，看過 ${lib.watched} 段）` : "正在看的影片（影片庫還沒準備好）";
  const v = w.now || {}, key = `${v.id}|${v.looking}|${v.note || ""}`;
  if (key !== watchKey && v.id != null) {
    watchKey = key;
    const vid = v.video || {};
    const most = Math.max(1e-6, ...(v.motion || [0]));
    const bars = (v.motion || []).map(x => `<i style="height:${Math.max(2, Math.round((x || 0) / most * 60))}px"></i>`).join("");
    $("watch-now").innerHTML = `<div class="title">${esc(vid.title || v.title)}
        ${v.looking ? '<span class="looking">正在看…</span>' : `<span class="dim">（${ago(now, v.time)}）</span>`}</div>
      ${vid.license ? `<div class="credit">${esc(vid.license)} · ${esc(vid.source)}</div>` : ""}
      <video controls preload="metadata" src="/video/${v.id}" style="width:100%;max-height:420px;margin:10px 0;border-radius:6px;background:#000"></video>
      <div class="dim">動作量（每秒一格）</div><div class="loud">${bars}</div>
      <div class="frames">${(v.keyframes || []).map(k => `<figure><img src="/frame/${k.file}" alt=""><figcaption>${Math.round(k.t)} 秒</figcaption></figure>`).join("")}</div>
      <div class="labels">${(v.labels || []).map(([l, c]) => `<span>${esc(l)} ${Math.round(c * 100)}%</span>`).join("")}</div>
      ${(v.timeline || []).length ? `<div class="credit">${v.timeline.map(t => `${Math.round(t.start)}–${Math.round(t.end)} 秒 ${esc(t.label)}`).join("　")}</div>` : ""}
      ${(v.cuts || []).length ? `<div class="credit">換場景：${v.cuts.map(c => Math.round(c) + " 秒").join("、")}</div>` : ""}
      ${v.heard ? `<div class="credit">聽到：${esc(v.heard)}</div>` : ""}
      ${v.seen ? `<div class="said"><b>眼睛看到（${v.mode === "together" ? "關鍵格一起看" : "一格一格看"}）</b>${esc(v.seen)}</div>` : ""}
      ${v.note ? `<div class="said"><b>它的感想</b>${esc(v.note)}</div>` : ""}`;
  }
  list("films", (w.films || []).map(f => `<li><time>${clock(f.time)}</time><b>${esc(f.setup)}</b>
      <video controls preload="none" src="/animation/${encodeURIComponent(f.animation)}.mp4" style="width:100%;max-width:600px;display:block;margin:6px 0"></video>
      ${f.watched ? `<div class="said"><b>它看到</b>${esc(f.watched)}</div>` : ""}</li>`));
}

function renderLab(l, now) {
  if (!l) return;
  const errs = l.error.length ? Math.round(l.error.slice(-5).reduce((a, b) => a + b, 0) / Math.min(5, l.error.length) * 100) : null;
  $("lab-title").textContent = `實驗（做過 ${l.count} 次${errs != null ? `，最近的預測平均差 ${errs}%` : ""}）`;
  const f = l.found[0];
  if (f && labKey !== `${f.time}`) {
    labKey = `${f.time}`;
    $("lab-now").innerHTML = `${f.drawing ? `<img src="/drawing/${encodeURIComponent(f.drawing)}" alt="" style="max-width:100%;border-radius:6px">` : ""}
      <div class="title">${esc(f.setup)} <span class="dim">（${ago(now, f.time)}）</span></div>
      ${f.why ? `<div class="said"><b>想知道</b>${esc(f.why)}</div>` : ""}
      <div class="said"><b>它的預測</b>${esc(f.prediction || "（沒有預測）")}</div>
      <div class="said"><b>量到的</b>${esc(f.measured)}</div>
      <div class="said"><b>對照</b>${esc(f.comparison)}</div>
      ${f.lesson ? `<div class="said"><b>學到</b>${esc(f.lesson)}</div>` : ""}
      ${f.next ? `<div class="said"><b>下次想試</b>${esc(f.next)}</div>` : ""}`;
  }
  list("lab-book", l.found.map(x => `<li><time>${clock(x.time)}</time><b>${esc(x.setup)}</b>${x.error != null ? ` <span class="dim">差 ${Math.round(x.error * 100)}%</span>` : ""}<br>${esc(x.lesson || "")}</li>`));
}

let mapKey = "";
function renderMap(k) {
  if (!k) { $("map-title").textContent = "知識地圖（還沒有）"; return; }
  $("map-title").textContent = `知識地圖：${k.concepts} 個概念、${k.links} 條連結，來自 ${k.things} 件事`;
  const key = k.nodes.map(n => n.id).join(",") + "|" + k.edges.length;
  if (key === mapKey || !document.getElementById("tab-map").classList.contains("on")) return;
  mapKey = key;
  const svg = $("graph"), W = svg.clientWidth || 900, H = 640;
  const nodes = k.nodes.map((n, i) => ({...n, x: W / 2 + 200 * Math.cos(i), y: H / 2 + 200 * Math.sin(i), vx: 0, vy: 0}));
  const at = Object.fromEntries(nodes.map(n => [n.id, n]));
  const edges = k.edges.filter(e => at[e.a] && at[e.b]);
  for (let step = 0; step < 300; step++) {  // a small force layout: springs on links, everyone repels
    for (const a of nodes) for (const b of nodes) if (a !== b) {
      const dx = a.x - b.x, dy = a.y - b.y, d2 = dx * dx + dy * dy + 0.01, f = 1800 / d2;
      a.vx += dx * f / Math.sqrt(d2); a.vy += dy * f / Math.sqrt(d2);
    }
    for (const e of edges) {
      const a = at[e.a], b = at[e.b], dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) + 0.01, f = (d - 90) * 0.02;
      a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f;
    }
    for (const n of nodes) {
      n.vx += (W / 2 - n.x) * 0.002; n.vy += (H / 2 - n.y) * 0.002;
      n.x = Math.max(30, Math.min(W - 30, n.x + n.vx * 0.5)); n.y = Math.max(20, Math.min(H - 20, n.y + n.vy * 0.5));
      n.vx *= 0.6; n.vy *= 0.6;
    }
  }
  svg.innerHTML = edges.map(e => `<line x1="${at[e.a].x}" y1="${at[e.a].y}" x2="${at[e.b].x}" y2="${at[e.b].y}" stroke-width="${Math.min(4, e.count)}"><title>${esc(e.relation)}</title></line>`).join("")
    + nodes.map(n => `<circle data-id="${n.id}" cx="${n.x}" cy="${n.y}" r="${4 + Math.min(10, n.mentions + n.degree)}" fill="${n.degree ? "#e3b341" : "#6e7681"}"></circle>`
      + `<text x="${n.x + 8}" y="${n.y + 4}">${esc(n.name)}</text>`).join("");
  svg.querySelectorAll("circle").forEach(c => c.onclick = () => {
    const id = +c.dataset.id, n = at[id];
    const links = edges.filter(e => e.a === id || e.b === id).map(e => `${esc(e.relation)} → ${esc(at[e.a === id ? e.b : e.a].name)}`);
    $("map-pick").innerHTML = `<p><b>${esc(n.name)}</b>：提到 ${n.mentions} 次。${links.join("；") || "還沒有連結"}</p>`;
  });
}
window.addEventListener("hashchange", () => { mapKey = ""; tick(); });

const ZH_PHASE = {"night":"夜","dawn":"黎明","day":"白天","dusk":"黃昏"};
const ZH_WEATHER = {"clear":"晴","cloudy":"多雲","rain":"雨","windy":"有風","fog":"霧","snow":"雪","storm":"暴風雨"};
let worldPicAt = 0;
async function worldTick() {
  if (!document.getElementById("tab-world").classList.contains("on") || document.hidden) return;
  let w; try { w = await (await fetch("/api/world", {cache: "no-store"})).json(); } catch (e) { return; }
  const t = w.time, wx = w.weather;
  const lines = [];
  if (t) lines.push(`第 ${t.day} 天 ${t.clock}（${ZH_PHASE[t.phase] || t.phase}），${wx ? (ZH_WEATHER[wx.kind] || wx.kind) + " " + wx.temp_c + " °C" : ""}`);
  if (t) lines.push(w.in ? "<b>Aether 在世界裡</b>" + (w.walking ? `，正走向 ${esc(w.walking)}` : "") + (w.holding ? `，拿著 ${esc(w.holding)}` : "")
                         : "Aether 不在世界裡（身體留在原地）");
  if (w.at) lines.push(`位置 (${w.at.map(v => (+v).toFixed(1)).join(", ")})，面向 ${esc(w.facing || "-")}`);
  if (t) lines.push(`名字：${esc(w.name || "（還沒選）")}；代稱：${esc(w.pronouns || "（還沒選）")}`);
  const look = Object.entries(w.look || {}).map(([k, v]) => `${esc(k)}: ${esc(v)}`);
  if (t) lines.push(`外表：${look.length ? look.join("，") : "（還沒選）"}`);
  if (w.error) lines.push(`<span class="dim">${esc(w.error)}</span>`);
  $("world-info").innerHTML = lines.map(l => `<p>${l}</p>`).join("") || "世界沒有回應。";
  $("world-info").classList.remove("empty");
  if (w.picture_at !== worldPicAt || !w.picture_at || Date.now() / 1000 - w.picture_at >= w.every) {
    const img = new Image();
    img.onload = () => { $("world-pic").innerHTML = ""; $("world-pic").classList.remove("empty"); img.style.maxWidth = "100%"; img.style.borderRadius = "6px"; $("world-pic").appendChild(img); };
    img.src = "/world/monitor.png?" + Date.now();
    worldPicAt = w.picture_at;
  }
  if (w.picture_at) $("world-when").textContent = `畫面時間 ${new Date(w.picture_at * 1000).toLocaleTimeString()}，每 ${w.every} 秒更新一次，在 G16 的 Arc 上畫`;
}
setInterval(worldTick, 5000); window.addEventListener("hashchange", worldTick); worldTick();

async function tick() {
  try { render(await (await fetch("/api/state", {cache: "no-store"})).json()); } catch (e) {}
}
tick(); setInterval(tick, 5000);
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def file(self, path: Path, base: Path) -> None:
        try:
            resolved = path.resolve()
            resolved.relative_to(base.resolve())  # never outside its folder
            body = resolved.read_bytes()
        except (OSError, ValueError):
            return self.send(404, b"not found", "text/plain")
        kind = KINDS.get(resolved.suffix.lower(), "application/octet-stream")
        wanted = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
        if wanted and body:  # M35: <video> asks for parts
            start = int(wanted.group(1)) if wanted.group(1) else max(0, len(body) - int(wanted.group(2) or 0))
            end = int(wanted.group(2)) if wanted.group(1) and wanted.group(2) else len(body) - 1
            end = min(end, len(body) - 1)
            if start > end:
                return self.send(416, b"", "text/plain")
            self.send_response(206)
            self.send_header("Content-Type", kind)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            self.wfile.write(body[start:end + 1])
            return
        self.send(200, body, kind)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/":
            return self.send(200, PAGE.encode(), "text/html; charset=utf-8")
        if path == "/api/world":  # 12-16: the world's monitor
            return self.send(200, json.dumps(MONITOR.summary(), ensure_ascii=False).encode(), "application/json")
        if path == "/world/monitor.png":
            png = MONITOR.picture()
            return self.send(200, png, "image/png") if png else self.send(503, b"no picture yet", "text/plain")
        if path == "/api/state":
            return self.send(200, json.dumps(state(), ensure_ascii=False).encode(), "application/json")
        if path.startswith("/image/") and path[7:].isdigit():
            entry = catalogue(int(path[7:]))
            if entry is None:
                return self.send(404, b"not found", "text/plain")
            return self.file(IMAGES / entry["file"], IMAGES)
        if path.startswith("/drawing/") and DRAWING_NAME.match(path[9:]):
            return self.file(DRAWINGS / path[9:], DRAWINGS)
        if path.startswith("/sound/") and path[7:].isdigit():
            entry = sound(int(path[7:]))
            if entry is None:
                return self.send(404, b"not found", "text/plain")
            return self.file(SOUNDS / entry["file"], SOUNDS)
        if path.startswith("/tune/") and TUNE_NAME.match(path[6:]):
            return self.file(MUSIC / path[6:], MUSIC)
        if path.startswith("/video/") and path[7:].isdigit():
            entry = video(int(path[7:]))
            if entry is None:
                return self.send(404, b"not found", "text/plain")
            return self.file(VIDEOS / entry["file"], VIDEOS)
        if path.startswith("/animation/") and ANIMATION_NAME.match(path[11:]):
            return self.file(ANIMATIONS / path[11:], ANIMATIONS)
        if path.startswith("/frame/") and FRAME_NAME.match(path[7:]):
            return self.file(FRAMES / path[7:], FRAMES)
        return self.send(404, b"not found", "text/plain")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
