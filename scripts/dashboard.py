#!/usr/bin/env python3
"""A local, read-only dashboard of what Aether is seeing and doing (12-11).

    .venv/bin/python scripts/dashboard.py            # http://127.0.0.1:8765

It reads Aether's state files (drives.json, garden.json, the life log, the image catalogue, its drawings) and
never writes anything or talks to the daemon. It listens on 127.0.0.1 only. The page asks for new state every
few seconds.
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

DATA = Path(settings.DATA_DIR)
DRIVES = DATA / "mind" / "drives.json"
GARDEN = DATA / "mind" / "garden.json"
LIFELOG = DATA / "identity" / "lifelog.jsonl"
IMAGES = Path(settings.IMAGES_DIR)
DRAWINGS = DATA / "drawings"
DRAWING_NAME = re.compile(r"^[A-Za-z0-9_-]{1,80}\.png$")

_last: dict[Path, object] = {}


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
                   "beds": [{k: b.get(k) for k in ("stage", "species", "water", "weeds", "health")}
                            for b in garden.get("beds") or []]},
        "life": life(),
    }


PAGE = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><title>Aether 正在看什麼</title>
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
  @media (max-width: 900px) { main { grid-template-columns: 1fr; } }
</style></head>
<body>
<header><h1>Aether</h1><span class="mood" id="mood"></span><span class="doing" id="doing"></span></header>
<main>
  <section class="card" id="seeing"><h2>正在看</h2><div class="empty">還沒看過圖。</div></section>
  <div class="side">
    <section class="card"><h2>花園</h2><div id="garden-meta" class="credit"></div><div class="garden" id="garden"></div></section>
    <section class="card drawing"><h2>最近的畫</h2><div id="drawing" class="empty">還沒畫過。</div></section>
    <section class="card"><h2>最近做的事</h2><ol id="life"></ol></section>
  </div>
</main>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const clock = t => { const d = new Date(t * 1000); return d.toLocaleString("zh-TW", {month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false}); };
const ago = (now, t) => { const m = Math.round((now - t) / 60); return m < 1 ? "剛剛" : m < 60 ? `${m} 分鐘前` : `${Math.round(m/60)} 小時前`; };
const STAGE = {empty:"", seed:"種子", sprout:"發芽", flowering:"開花", seeding:"結籽", dead:"枯死"};
let shown = "";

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
  $("garden-meta").textContent = g.beds.length ? `第 ${g.day} 天 · ${g.weather}` : "";
  $("garden").innerHTML = g.beds.map(b => `<div class="bed" title="${esc(b.species)} 健康 ${Math.round((b.health||0)*100)}%">
      ${esc(STAGE[b.stage] ?? b.stage)}${b.species ? "<br>" + esc(b.species) : ""}<div class="water" style="width:${Math.round((b.water||0)*100)}%"></div></div>`).join("");
  if (s.drawing) $("drawing").innerHTML = `<img src="/drawing/${encodeURIComponent(s.drawing)}" alt="">`;
  $("life").innerHTML = s.life.map(e => `<li><time>${clock(e.time)}</time>${esc(e.text)}</li>`).join("");
}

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
        kind = "image/png" if resolved.suffix.lower() == ".png" else "image/jpeg"
        self.send(200, body, kind)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/":
            return self.send(200, PAGE.encode(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self.send(200, json.dumps(state(), ensure_ascii=False).encode(), "application/json")
        if path.startswith("/image/") and path[7:].isdigit():
            entry = catalogue(int(path[7:]))
            if entry is None:
                return self.send(404, b"not found", "text/plain")
            return self.file(IMAGES / entry["file"], IMAGES)
        if path.startswith("/drawing/") and DRAWING_NAME.match(path[9:]):
            return self.file(DRAWINGS / path[9:], DRAWINGS)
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
