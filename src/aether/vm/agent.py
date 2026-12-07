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
import socket
import subprocess
import threading

PORT = 5000
WORLD = "/srv/world"
DISPLAY = {"DISPLAY": ":0"}
APPS = {"mousepad": ["mousepad"], "xterm": ["xterm"]}
KEYS = {"Enter": "Return", "Backspace": "BackSpace", "Ctrl+S": "ctrl+s", "Ctrl+N": "ctrl+n", "Ctrl+A": "ctrl+a",
        "Ctrl+Q": "ctrl+q", "Escape": "Escape", "Tab": "Tab"}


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
}


def serve(conn):
    with conn, conn.makefile("rwb") as stream:
        for line in stream:
            reply = {"id": None}
            try:
                request = json.loads(line)
                reply["id"] = request.get("id")
                params = dict(request.get("params") or {})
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
