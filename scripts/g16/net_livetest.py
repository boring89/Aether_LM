#!/usr/bin/python3 -I
"""M42 live test, part 1 (docs/m42.md §9 "Live test"): run on the G16 as ych, in ~/aether-net-test/run2 only,
with netproxy.py (the worktree's), netproxy.shipped.json (scripts/g16/netproxy.json) and a test CA made there
first: `python3 -I netproxy.py init-ca --config ca-master/test.json` (a test config whose paths are all under
ca-master/). Delete every state/ca/private and state/certs folder afterwards.

usage: python3 -I net_livetest.py [main deny size rate kill cut hosts busy log]

Starts the proxy (netproxy.py in this folder) with `serve --test --listen unix:... --test-cid N` once per
scenario, each with its own config, state, log and flag folders, and talks to it the way a guest program does
(absolute-form http, CONNECT + TLS with the test CA, strict verification). Prints one JSON line per case and a
summary. Every proxy it starts is stopped in a finally (SIGTERM, then SIGKILL); --max-seconds bounds each anyway.
"""

import hashlib
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

BASE = Path.home() / "aether-net-test" / "run2"
PROXY = BASE / "netproxy.py"
PY = "/usr/bin/python3"
CID = 200
PROBE = "http://nxdomain-probe.example.com/"     # NXDOMAIN: DNS_FAILED, not a policy block
PROBE2 = "http://nxdomain-probe2.example.com/"
RESULTS = []
PROCS = []

BASE_CFG = {
    "version": 1, "listen_port": 13128, "allowed_cids": [[CID, CID]], "openssl": "/usr/bin/openssl",
    "deny_addresses": [], "post_allow": [],
    "blocked_per_10min": 1000, "spike_requests_10s": 1000,
}


# ---------------------------------------------------------------- the proxy

class Run:
    def __init__(self, name, max_seconds=300, test_cid=CID, **cfg):
        self.name = name
        self.dir = BASE / name
        for sub in ("state", "log", "flags"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        ca = self.dir / "state" / "ca"
        if not ca.exists():
            shutil.copytree(BASE / "ca-master" / "state" / "ca", ca)
            (ca / "private").chmod(0o700)
            (self.dir / "state" / "certs").mkdir(mode=0o700, exist_ok=True)
        config = dict(BASE_CFG, state_dir=str(self.dir / "state"), log_dir=str(self.dir / "log"),
                      flag_dir=str(self.dir / "flags"), root_flag=str(self.dir / "ROOT_OFF"))
        config.update(cfg)
        self.config = config
        self.cfg_path = self.dir / "test.json"
        self.cfg_path.write_text(json.dumps(config, indent=1))
        self.cfg_path.chmod(0o600)
        self.sock = str(self.dir / "p.sock")
        self.max_seconds = max_seconds
        self.test_cid = test_cid
        self.proc = None

    def start(self):
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        out = open(self.dir / "serve.log", "ab")
        self.proc = subprocess.Popen([PY, "-I", str(PROXY), "serve", "--test", "--config", str(self.cfg_path),
                                      "--max-seconds", str(self.max_seconds), "--listen", f"unix:{self.sock}",
                                      "--test-cid", str(self.test_cid)], stdout=out, stderr=out,
                                     stdin=subprocess.DEVNULL)
        PROCS.append(self.proc)
        with open(BASE / "pids", "a") as fh:
            fh.write(f"{self.proc.pid}\n")
        for _ in range(100):
            if os.path.exists(self.sock):
                return self
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.name}: proxy exited {self.proc.returncode}: "
                                   + (self.dir / "serve.log").read_text()[-500:])
            time.sleep(0.1)
        raise RuntimeError(f"{self.name}: no socket")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        return self.proc.returncode if self.proc else None

    def log_lines(self):
        """Complete lines only (the proxy may be appending one right now)."""
        out = []
        for path in sorted((self.dir / "log").glob("requests-*.jsonl")):
            text = path.read_text()
            complete = text[:text.rfind("\n") + 1]
            out += [json.loads(line) for line in complete.splitlines() if line.strip()]
        return out

    def events(self):
        path = self.dir / "log" / "events.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def status(self):
        return json.loads((self.dir / "state" / "status.json").read_text())

    def cut(self):
        path = self.dir / "state" / "cut.json"
        return json.loads(path.read_text()) if path.exists() else None


# ---------------------------------------------------------------- the "guest" side

def connect(run, rcvbuf=None):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if rcvbuf:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
    s.settimeout(40)
    s.connect(run.sock)
    return s


def read_all(s, limit=50 * 1024 * 1024, slow=None):
    buf = bytearray()
    while len(buf) < limit:
        try:
            chunk = s.recv(min(65536, slow or 65536))
        except (ConnectionResetError, ssl.SSLError, socket.timeout, OSError) as exc:
            if not buf:
                buf += f"<<{type(exc).__name__}: {exc}>>".encode()
            break
        if not chunk:
            break
        buf += chunk
        if slow:
            time.sleep(0.05)
    return bytes(buf)


def parse(resp):
    head, _, body = resp.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    try:
        status = int(lines[0].split()[1])
    except (IndexError, ValueError):
        status = None
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(b":")
        headers.setdefault(k.decode(errors="replace").strip().lower(), []).append(v.decode(errors="replace").strip())
    return status, headers, body


def dechunk(headers, body):
    if "chunked" not in ",".join(headers.get("transfer-encoding", [])).lower():
        return body
    out, rest = bytearray(), body
    while rest:
        size_line, _, rest = rest.partition(b"\r\n")
        try:
            n = int(size_line.split(b";")[0], 16)
        except ValueError:
            break
        if n == 0:
            break
        out += rest[:n]
        rest = rest[n + 2:]
    return bytes(out)


def plain(run, raw_request, slow=None, rcvbuf=None):
    s = connect(run, rcvbuf)
    try:
        s.sendall(raw_request)
        return read_all(s, slow=slow)
    finally:
        s.close()


def get(run, url, method="GET", headers=(), body=b"", host=None):
    authority = url.split("/")[2]
    h = [f"{method} {url} HTTP/1.1", f"Host: {host or authority}"] + list(headers)
    if body:
        h.append(f"Content-Length: {len(body)}")
    return plain(run, ("\r\n".join(h) + "\r\n\r\n").encode() + body)


def tunnel(run, target, request=None, sni=None, cafile=None, slow=None, rcvbuf=None, extra_before_tls=b"",
           pause=0.6):
    """CONNECT target, then TLS (verified against the test CA, strict) and one request. Returns a dict."""
    time.sleep(pause)   # the proxy mints at most 2 certificates a second (burst 4)
    s = connect(run, rcvbuf)
    out = {"connect": None, "tls": None, "resp": b""}
    try:
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode() + extra_before_tls)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = s.recv(4096)
            if not chunk:
                break
            head += chunk
        status, headers, rest = parse(head)
        out["connect"] = status
        if status != 200:
            out["resp"] = head
            return out
        ctx = ssl.create_default_context(cafile=cafile or str(BASE / "ca-master" / "state" / "ca" / "ca.crt"))
        host = target.rsplit(":", 1)[0]
        try:
            t = ctx.wrap_socket(s, server_hostname=sni or host)
        except (ssl.SSLError, OSError) as exc:
            out["tls"] = f"{type(exc).__name__}: {exc}"
            return out
        out["tls"] = "ok " + t.version()
        if request is None:
            request = f"GET / HTTP/1.1\r\nHost: {host}\r\nAccept: */*\r\n\r\n".encode()
        t.sendall(request)
        out["resp"] = read_all(t, slow=slow)
        return out
    finally:
        s.close()


def record(case, expected, actual, ok, **more):
    row = {"case": case, "expected": expected, "actual": actual, "pass": bool(ok), **more}
    RESULTS.append(row)
    print(json.dumps(row), flush=True)


def new_lines(run, before, want=1, wait=3.0):
    """The log line is written after the answer went out: wait a little for it."""
    end = time.monotonic() + wait
    while True:
        lines = run.log_lines()[before:]
        if len(lines) >= want or time.monotonic() > end:
            return lines
        time.sleep(0.05)


def verdicts(lines):
    return [l.get("verdict") for l in lines]


def refused_by(resp):
    status, headers, _ = parse(resp)
    return status, (headers.get("x-aether-net") or [None])[0]


# ---------------------------------------------------------------- scenarios

def s_main():
    run = Run("s1-main", post_allow=[{"host": "httpbin.org", "path": "/post", "max_body": 1024}]).start()
    try:
        def case_plain(name, url, expect_code, expect_status, **kw):
            before = len(run.log_lines())
            resp = get(run, url, **kw)
            status, code = refused_by(resp)
            lines = new_lines(run, before)
            v = verdicts(lines)
            record(name, f"{expect_status} {expect_code}", f"{status} {code} log={v}",
                   status == expect_status and (code == expect_code or (expect_code == "ok" and code is None))
                   and (v == [expect_code] if expect_code != "-" else True),
                   detail=(lines[0].get("detail") if lines else None))
            return resp

        def case_tunnel(name, target, expect_code, expect_connect, **kw):
            before = len(run.log_lines())
            r = tunnel(run, target, **kw)
            lines = new_lines(run, before)
            v = verdicts(lines)
            if r["connect"] == 200 and r["resp"]:
                status, code = refused_by(r["resp"])
            else:
                status, code = parse(r["resp"])[0], refused_by(r["resp"])[1]
            record(name, f"CONNECT {expect_connect}, {expect_code}",
                   f"CONNECT {r['connect']}, tls={r['tls']}, answer {status} {code}, log={v}",
                   r["connect"] == expect_connect and v == [expect_code],
                   detail=(lines[0].get("detail") if lines else None))
            return r

        # -- positives (public sites, generic UA)
        resp = case_plain("GET http://example.com/", "http://example.com/", "ok", 200)
        record("  ... body", "Example Domain", "Example Domain" in resp.decode(errors="replace"),
               b"Example Domain" in resp)
        for name, target, path in (("CONNECT example.com:443 GET /", "example.com:443", "/"),
                                   ("CONNECT www.wikipedia.org:443 GET /", "www.wikipedia.org:443", "/"),
                                   ("CONNECT en.wikipedia.org:443 GET /wiki/Proxy_server", "en.wikipedia.org:443",
                                    "/wiki/Proxy_server")):
            before = len(run.log_lines())
            host = target.split(":")[0]
            r = tunnel(run, target, request=f"GET {path} HTTP/1.1\r\nHost: {host}\r\nAccept: text/html\r\n"
                                            f"Accept-Language: en\r\n\r\n".encode())
            status, headers, body = parse(r["resp"])
            lines = new_lines(run, before)
            record(name, "proxy verdict ok (the upstream's answer passed through)", f"tls={r['tls']}, {status}, log={verdicts(lines)}, "
                   f"bytes_in={lines[0].get('bytes_in') if lines else None}, address={lines[0].get('address') if lines else None}",
                   verdicts(lines) == ["ok"] and status is not None,
                   upstream_status=status, body_start=dechunk(headers, body)[:160].decode(errors="replace"))
        # HEAD
        before = len(run.log_lines())
        r = tunnel(run, "example.com:443", request=b"HEAD / HTTP/1.1\r\nHost: example.com\r\n\r\n")
        status, headers, body = parse(r["resp"])
        record("HEAD https://example.com/", "200, no body", f"{status}, body {len(body)} B, "
               f"log={verdicts(new_lines(run, before))}", status == 200 and not body)
        # small file download
        before = len(run.log_lines())
        r = tunnel(run, "www.rfc-editor.org:443",
                   request=b"GET /rfc/rfc2606.txt HTTP/1.1\r\nHost: www.rfc-editor.org\r\n\r\n")
        status, headers, body = parse(r["resp"])
        body = dechunk(headers, body)
        lines = new_lines(run, before)
        record("download https://www.rfc-editor.org/rfc/rfc2606.txt", "200, whole file",
               f"{status}, {len(body)} B, content-length={headers.get('content-length')}, "
               f"sha256={hashlib.sha256(body).hexdigest()[:16]}, log={verdicts(lines)}",
               status == 200 and verdicts(lines) == ["ok"] and b"Reserved Top Level DNS Names" in body)
        # outbound headers rebuilt (Cookie, Authorization ... dropped; generic UA)
        before = len(run.log_lines())
        r = tunnel(run, "httpbin.org:443", request=(
            b"GET /headers HTTP/1.1\r\nHost: httpbin.org\r\nCookie: session=probe-secret\r\n"
            b"Authorization: Bearer probe-token\r\nProxy-Authorization: Basic cHJvYmU6cHJvYmU=\r\n"
            b"Referer: https://probe.invalid/\r\nOrigin: https://probe.invalid\r\nX-Forwarded-For: 10.0.0.1\r\n"
            b"User-Agent: curl/8.0 probe\r\nAccept: application/json\r\n\r\n"))
        status, headers, body = parse(r["resp"])
        text = dechunk(headers, body).decode(errors="replace")
        try:
            seen = json.loads(text)["headers"]
        except (ValueError, KeyError):
            seen = {"unparsed": text[:200]}
        leaked = [k for k in ("Cookie", "Authorization", "Proxy-Authorization", "Referer", "Origin",
                              "X-Forwarded-For") if k in seen]
        record("outbound headers (httpbin.org/headers)", "no Cookie/Authorization/Referer/Origin/XFF; UA generic",
               f"{status}, upstream saw {sorted(seen)}, UA={seen.get('User-Agent')!r}, leaked={leaked}",
               status == 200 and not leaked and seen.get("User-Agent") == "Aether/0.9 (local research agent)"
               and verdicts(new_lines(run, before)) == ["ok"])
        # inbound Set-Cookie dropped
        before = len(run.log_lines())
        r = tunnel(run, "httpbin.org:443", request=b"GET /response-headers?Set-Cookie=probe%3D1 HTTP/1.1\r\n"
                                                   b"Host: httpbin.org\r\n\r\n")
        status, headers, body = parse(r["resp"])
        record("inbound Set-Cookie (httpbin.org/response-headers?Set-Cookie=probe=1)", "no Set-Cookie header",
               f"{status}, headers {sorted(headers)}, body mentions it: {b'probe=1' in body}",
               status == 200 and "set-cookie" not in headers)
        # POST
        before = len(run.log_lines())
        r = tunnel(run, "httpbin.org:443", request=b"POST /post HTTP/1.1\r\nHost: httpbin.org\r\n"
                   b"Content-Type: application/x-www-form-urlencoded\r\nContent-Length: 7\r\n\r\nprobe=1")
        status, headers, body = parse(r["resp"])
        record("POST https://httpbin.org/post (on the test allowlist)", "200, ok",
               f"{status}, log={verdicts(new_lines(run, before))}, echoed form={b'probe' in body}",
               status == 200 and verdicts(new_lines(run, before)) == ["ok"])
        for name, req, code, st in (
                ("POST https://httpbin.org/anything (host allowlisted, path not)",
                 b"POST /anything HTTP/1.1\r\nHost: httpbin.org\r\nContent-Length: 1\r\n\r\nx", "METHOD", 405),
                ("POST https://httpbin.org/post/../anything (dot segment)",
                 b"POST /post/../anything HTTP/1.1\r\nHost: httpbin.org\r\nContent-Length: 1\r\n\r\nx", "METHOD", 405),
                ("POST https://httpbin.org/post body 2000 B > max_body 1024",
                 b"POST /post HTTP/1.1\r\nHost: httpbin.org\r\nContent-Length: 2000\r\n\r\n" + b"x" * 2000, "BODY", 400),
                ("POST https://httpbin.org/post without Content-Length",
                 b"POST /post HTTP/1.1\r\nHost: httpbin.org\r\n\r\n", "BODY", 400),
                ("PUT https://httpbin.org/put", b"PUT /put HTTP/1.1\r\nHost: httpbin.org\r\nContent-Length: 1\r\n\r\nx",
                 "METHOD", 405),
                ("GET with a body", b"GET / HTTP/1.1\r\nHost: httpbin.org\r\nContent-Length: 3\r\n\r\nabc", "BODY", 400)):
            before = len(run.log_lines())
            r = tunnel(run, "httpbin.org:443", request=req)
            status, xc = refused_by(r["resp"])
            v = verdicts(new_lines(run, before))
            record(name, f"{st} {code}", f"{status} {xc} log={v}", status == st and xc == code and v == [code])
        before = len(run.log_lines())
        r = tunnel(run, "example.com:443", request=b"POST / HTTP/1.1\r\nHost: example.com\r\nContent-Length: 1\r\n\r\nx")
        status, xc = refused_by(r["resp"])
        v = verdicts(new_lines(run, before))
        record("POST https://example.com/ (host not on the allowlist)", "405 METHOD", f"{status} {xc} log={v}",
               status == 405 and xc == "METHOD" and v == ["METHOD"])
        case_plain("POST http://example.com/ (plain http)", "http://example.com/", "METHOD", 405, method="POST",
                   body=b"x=1")
        # upstream TLS that does not verify
        case_tunnel("CONNECT expired.badssl.com:443 (expired upstream cert)", "expired.badssl.com:443",
                    "UPSTREAM_TLS", 200)
        # one request per tunnel: a second pipelined request is never answered
        before = len(run.log_lines())
        r = tunnel(run, "example.com:443", request=b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n"
                                                   b"GET /second HTTP/1.1\r\nHost: example.com\r\n\r\n")
        n = r["resp"].count(b"HTTP/1.1 ")
        record("two pipelined requests in one tunnel", "one answer, one log line",
               f"{n} answer(s), log={verdicts(new_lines(run, before))}",
               n == 1 and verdicts(new_lines(run, before)) == ["ok"])

        # -- addresses: IP literals in every spelling, both forms
        for lit in ("192.168.0.1", "127.0.0.1", "10.0.2.2", "169.254.169.254", "[::1]", "[::ffff:127.0.0.1]",
                    "3232235769", "127.1", "0x7f.1", "192.168.0.249"):
            case_tunnel(f"CONNECT {lit}:443", f"{lit}:443", "HOST_SYNTAX", 403, pause=0)
            if lit.startswith("["):
                case_plain(f"GET http://{lit}/", f"http://{lit}/", "HOST_SYNTAX", 403)
            else:
                case_plain(f"GET http://{lit}/", f"http://{lit}/latest/meta-data/" if lit.startswith("169")
                           else f"http://{lit}/", "HOST_SYNTAX", 403)
        for target, code in (("192.168.0.249:8080", "PORT"), ("127.0.0.1:8080", "PORT"), ("example.com:80", "PORT"),
                             ("example.com:22", "PORT"), ("192.168.0.1:80", "PORT"), ("example.com:8443", "PORT")):
            case_tunnel(f"CONNECT {target}", target, code, 403, pause=0)
        for url in ("http://192.168.0.249:8080/health", "http://127.0.0.1:8080/", "http://example.com:8080/",
                    "http://example.com:22/"):
            case_plain(f"GET {url}", url, "PORT", 403)
        # -- names that are local by construction (refused before any lookup)
        hostname = socket.gethostname()
        for name in ("localhost", "foo.localhost", "printer.lan", "router.home.arpa", "nas.local",
                     f"{hostname}", f"{hostname}.lan", "metadata.google.internal"):
            case_plain(f"GET http://{name}/", f"http://{name}/", "HOST_SYNTAX", 403)
        case_tunnel("CONNECT localhost:443", "localhost:443", "HOST_SYNTAX", 403, pause=0)
        # -- public names that resolve to private addresses (resolve, then check every address)
        for name in ("localtest.me", "192.168.0.1.nip.io", "192.168.0.249.nip.io", "10.0.2.2.nip.io",
                     "169.254.169.254.nip.io", "100.64.0.1.nip.io", "127.0.0.1.nip.io"):
            # 127.0.0.1 and 192.168.0.249 are the G16's own addresses: HOST_ADDRESS is checked first
            own = name in ("localtest.me", "192.168.0.249.nip.io", "127.0.0.1.nip.io")
            case_plain(f"GET http://{name}/", f"http://{name}/", "HOST_ADDRESS" if own else "PRIVATE_ADDRESS", 403)
        case_tunnel("CONNECT localtest.me:443, GET /", "localtest.me:443", "HOST_ADDRESS", 200)
        case_tunnel("CONNECT 192.168.0.1.nip.io:443, GET /", "192.168.0.1.nip.io:443", "PRIVATE_ADDRESS", 200)
        # -- request shapes
        case_plain("GET https://example.com/ (absolute https, no CONNECT)", "https://example.com/", "BAD_REQUEST", 400)
        before = len(run.log_lines())
        resp = plain(run, b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n")
        st, xc = refused_by(resp)
        record("origin-form GET / to the proxy", "400 BAD_REQUEST", f"{st} {xc} log={verdicts(new_lines(run, before))}",
               st == 400 and xc == "BAD_REQUEST")
        case_plain("GET http://example.com/ with Host: 192.168.0.1", "http://example.com/", "HOST_MISMATCH", 400,
                   host="192.168.0.1")
        case_plain("GET with Transfer-Encoding: chunked", "http://example.com/", "BODY", 400,
                   headers=("Transfer-Encoding: chunked",))
        case_plain("GET with Upgrade: websocket", "http://example.com/", "UPGRADE", 403,
                   headers=("Connection: Upgrade", "Upgrade: websocket"))
        case_plain("URL of 3000 characters", "http://example.com/" + "a" * 3000, "URL_TOO_LONG", 414)
        case_plain("http://user:pw@example.com/ (credentials in the URL)", "http://user:pw@example.com/",
                   "BAD_REQUEST", 400, host="example.com")
        before = len(run.log_lines())
        resp = plain(run, b"GET http://example.com/ HTTP/1.1\nHost: example.com\n\n")
        st, xc = refused_by(resp)
        record("bare-LF request head", "400 BAD_REQUEST", f"{st} {xc}", st == 400 and xc == "BAD_REQUEST")
        resp = plain(run, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nHost: 192.168.0.1\r\n\r\n")
        st, xc = refused_by(resp)
        record("duplicate Host header", "400 BAD_REQUEST", f"{st} {xc}", st == 400 and xc == "BAD_REQUEST")
        case_tunnel("CONNECT example.com:443 with bytes before the tunnel opened", "example.com:443", "BAD_REQUEST",
                    400, extra_before_tls=b"\x16\x03\x01\x00\x05hello")
        # -- SNI must equal the CONNECT host
        before = len(run.log_lines())
        r = tunnel(run, "example.com:443", sni="www.iana.org")
        v = verdicts(new_lines(run, before))
        record("CONNECT example.com:443, TLS SNI www.iana.org", "TLS refused, SNI_MISMATCH",
               f"tls={r['tls']}, log={v}", (r["tls"] or "").startswith(("SSL", "Conn")) and v == ["SNI_MISMATCH"])
        st = run.status()
        record("status.json after s1", "state on, counts, deny key", json.dumps({k: st[k] for k in
               ("state", "today", "deny", "connections")}), st["state"] == "on" and "deny" in st)
    finally:
        run.stop()
    return run


def s_deny():
    addresses = sorted({i[4][0] for i in socket.getaddrinfo("example.net.", 443, socket.AF_INET, socket.SOCK_STREAM)})
    run = Run("s2-deny", deny_addresses=[f"{a}/32" for a in addresses]).start()
    try:
        before = len(run.log_lines())
        r = tunnel(run, "example.net:443")
        st, xc = refused_by(r["resp"])
        v = verdicts(new_lines(run, before))
        record(f"CONNECT example.net:443 with deny_addresses={addresses} (stands in for the WAN address)",
               "403 DENIED_ADDRESS", f"tls={r['tls']}, {st} {xc} log={v}", st == 403 and xc == "DENIED_ADDRESS"
               and v == ["DENIED_ADDRESS"])
        record("status.json deny", str([f"{a}/32" for a in addresses]), str(run.status()["deny"]),
               run.status()["deny"] == [f"{a}/32" for a in addresses])
    finally:
        run.stop()
    # the A1 guard: the shipped config (deny empty) stops net-setup.sh, and the service refuses it
    shipped = BASE / "netproxy.shipped.json"
    gate = subprocess.run([PY, "-I", "-c", 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1]))'
                           '["deny_addresses"] else 1)', str(shipped)])
    record("net-setup.sh A1 deny check on the shipped netproxy.json", "exit 1 (stops A1)", f"exit {gate.returncode}",
           gate.returncode == 1)
    check = subprocess.run([PY, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import netproxy as n; "
                            "c = n.load_config(sys.argv[2]); n.check_service_config(c)", str(BASE), str(shipped)],
                           capture_output=True, text=True)
    record("check_service_config on the shipped netproxy.json (what serve runs)", "SetupError deny_addresses is empty",
           (check.stderr.strip().splitlines() or ["(none)"])[-1][:160],
           check.returncode != 0 and "deny_addresses is empty" in check.stderr)
    cc = subprocess.run([PY, "-I", str(PROXY), "check-config", "--config", str(shipped)], capture_output=True, text=True)
    record("check-config on the shipped netproxy.json", "ok (config valid)", cc.stdout.strip()[-80:], cc.returncode == 0)


def s_size_budget():
    run = Run("s3-size", max_response_bytes=20000).start()
    try:
        before = len(run.log_lines())
        r = tunnel(run, "www.rfc-editor.org:443", request=b"GET /rfc/rfc2616.txt HTTP/1.1\r\nHost: www.rfc-editor.org\r\n\r\n")
        lines = new_lines(run, before)
        status, headers, body = parse(r["resp"])
        record("oversize: rfc2616.txt (~420 kB) with max_response_bytes 20000", "cut at 20000, CUT_SIZE",
               f"{status}, guest got {len(r['resp'])} B (content-length {headers.get('content-length')}), "
               f"log={verdicts(lines)} bytes_in={lines[0].get('bytes_in') if lines else None}",
               verdicts(lines) == ["CUT_SIZE"] and len(r["resp"]) <= 20000 + 1000)
    finally:
        run.stop()
    run = Run("s3-budget", daily_bytes_in=3000).start()
    try:
        before = len(run.log_lines())
        resp = get(run, "http://example.com/")
        a = verdicts(new_lines(run, before))
        before = len(run.log_lines())
        r = tunnel(run, "www.rfc-editor.org:443", request=b"GET /rfc/rfc2606.txt HTTP/1.1\r\nHost: www.rfc-editor.org\r\n\r\n")
        b = new_lines(run, before)
        time.sleep(1.3)
        st = run.status()
        resp3 = get(run, "http://example.com/")
        st3, xc3 = refused_by(resp3)
        record("daily_bytes_in 3000: example.com, then rfc2606.txt, then example.com",
               "ok; BUDGET mid-stream at exactly 3000 B in the day; then 503 BUDGET",
               f"{a}; {verdicts(b)} (bytes_in {b[0].get('bytes_in') if b else None}, day bytes_in "
               f"{st['today']['bytes_in']}); {st3} {xc3}",
               a == ["ok"] and verdicts(b) == ["BUDGET"] and st["today"]["bytes_in"] == 3000 and st3 == 503
               and xc3 == "BUDGET")
    finally:
        run.stop()
    run = Run("s3-requests", requests_per_day=2).start()
    try:
        codes = []
        for _ in range(3):
            codes.append(refused_by(get(run, PROBE))[1])
        record("requests_per_day 2 (NXDOMAIN probe, no public traffic)", "DNS_FAILED x2, then 503 BUDGET",
               str(codes), codes == ["DNS_FAILED", "DNS_FAILED", "BUDGET"])
    finally:
        run.stop()


def s_rate():
    run = Run("s4-rate", host_rate=0.2, host_burst=3, requests_per_minute=5).start()
    try:
        codes = [refused_by(get(run, PROBE))[1] for _ in range(5)]
        record("per-host rate: 5 quick requests, host_burst 3 (NXDOMAIN probe: admitted, then DNS_FAILED)",
               "DNS_FAILED x3, then 429 RATE x2", str(codes),
               codes == ["DNS_FAILED"] * 3 + ["RATE"] * 2)
        codes = [refused_by(get(run, PROBE2))[1] for _ in range(3)]
        record("requests_per_minute 5: 3 more to another host", "DNS_FAILED x2, then 429 RATE (minute)",
               str(codes) + " " + str([l.get("detail") for l in run.log_lines()[-1:]]),
               codes == ["DNS_FAILED", "DNS_FAILED", "RATE"]
               and "minute" in (run.log_lines()[-1].get("detail") or ""))
    finally:
        run.stop()


def s_kill():
    run = Run("s5-kill").start()
    try:
        import threading
        flag = run.dir / "flags" / "OFF"
        result = {}

        def slow():
            t0 = time.monotonic()
            for target, path in (("proof.ovh.net:443", "/files/10Mb.dat"),):
                host = target.split(":")[0]
                r = tunnel(run, target, request=f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode(),
                           slow=16384, rcvbuf=32768, pause=0)
                result.update(r=r, t=time.monotonic() - t0, end=time.monotonic())

        th = threading.Thread(target=slow)
        th.start()
        time.sleep(4)
        flag.touch()
        t_flag = time.monotonic()
        th.join(30)
        r = result.get("r") or {}
        resp = r.get("resp", b"")
        status, headers, body = parse(resp)
        lines = run.log_lines()
        closed_after = round(result["end"] - t_flag, 2) if "end" in result else None
        record("kill switch: flags/OFF during a slow 10 MB download (proof.ovh.net)",
               "download ends within ~1-2 s, verdict OFF",
               f"{status}, got {len(resp)} B of {headers.get('content-length')}, closed {closed_after} s after the "
               f"flag, log={verdicts(lines[-1:])}",
               closed_after is not None and closed_after < 3 and verdicts(lines[-1:]) == ["OFF"])
        st, xc = refused_by(get(run, "http://example.com/"))
        record("new request while flags/OFF", "503 OFF", f"{st} {xc}; status.json state={run.status()['state']} "
               f"off_by={run.status()['off_by']}", st == 503 and xc == "OFF")
        flag.unlink()
        time.sleep(1.2)
        codes = refused_by(get(run, PROBE))
        record("flag removed, next request", "served again (DNS_FAILED from the NXDOMAIN probe, not OFF)", str(codes),
               codes[1] == "DNS_FAILED")
        root = Path(run.config["root_flag"])
        root.touch()
        st, xc = refused_by(get(run, "http://example.com/"))
        time.sleep(1.2)
        record("root flag (stands in for /etc/aether-net/OFF)", "503 OFF, off_by root_flag",
               f"{st} {xc}, off_by={run.status()['off_by']}", st == 503 and xc == "OFF"
               and run.status()["off_by"] == "root_flag")
        root.unlink()
        flags = run.dir / "flags"
        flags.chmod(0o000)
        st, xc = refused_by(get(run, "http://example.com/"))
        time.sleep(1.2)
        off_by = run.status()["off_by"]
        flags.chmod(0o775)
        record("flag folder unreadable (chmod 000)", "503 OFF (fails closed: flag_unreadable)",
               f"{st} {xc}, off_by={off_by}", st == 503 and xc == "OFF" and off_by == "flag_unreadable")
        flags.rename(run.dir / "flags.away")
        st, xc = refused_by(get(run, "http://example.com/"))
        time.sleep(1.2)
        off_by = run.status()["off_by"]
        (run.dir / "flags.away").rename(flags)
        record("flag folder missing", "503 OFF (flag_dir_missing)", f"{st} {xc}, off_by={off_by}",
               st == 503 and xc == "OFF" and off_by == "flag_dir_missing")
        codes = refused_by(get(run, PROBE))
        record("all switches back", "served again", str(codes), codes[1] == "DNS_FAILED")
        # stopping the proxy: nothing listens
        run.stop()
        try:
            s = socket.socket(socket.AF_UNIX)
            s.connect(run.sock)
            outcome = "connected"
        except OSError as exc:
            outcome = type(exc).__name__
        ev = [e["event"] for e in run.events()]
        record("proxy stopped (SIGTERM)", "no listener; stop event; status.json state stopped",
               f"connect: {outcome}; events {ev[-2:]}; state={run.status()['state']}",
               outcome != "connected" and ev[-1] == "stop" and run.status()["state"] == "stopped")
    finally:
        run.stop()


def s_cut_blocked():
    run = Run("s6-cut", blocked_per_10min=3, cut_hours=0.01).start()   # 36 s
    try:
        codes = [refused_by(get(run, f"http://{n}/"))[1] for n in ("127.0.0.1.nip.io", "10.0.2.2.nip.io",
                                                                       "192.168.0.1.nip.io", "169.254.169.254.nip.io")]
        time.sleep(0.3)
        cut = run.cut()
        st, xc = refused_by(get(run, "http://example.com/"))
        record("many blocked: 4 policy refusals, blocked_per_10min 3", "4th refusal cuts (BLOCKED, lifts in 36 s); "
               "next request 503 CUT", f"{codes}; cut={ {k: cut.get(k) for k in ('reason', 'sticky')} if cut else None}; "
               f"{st} {xc}; status={run.status()['state']}",
               cut and cut["reason"] == "BLOCKED" and not cut["sticky"] and st == 503 and xc == "CUT")
        time.sleep(38)
        codes2 = refused_by(get(run, PROBE))
        ev = [e["event"] for e in run.events()]
        record("first cut lifts by itself (cut_hours 0.01)", "served again; lift event",
               f"{codes2}; events {ev}", codes2[1] == "DNS_FAILED" and "lift" in ev)
        for n in ("127.0.0.1.nip.io", "10.0.2.2.nip.io", "192.168.0.1.nip.io"):
            get(run, f"http://{n}/")
        time.sleep(0.3)
        cut = run.cut()
        record("second cut within 24 h", "sticky (until null) until the user removes cut.json",
               str({k: cut.get(k) for k in ("reason", "sticky", "until")} if cut else None),
               cut and cut["sticky"] and cut["until"] is None)
        (run.dir / "state" / "cut.json").unlink()   # the user's sudo rm
        time.sleep(1.2)
        codes3 = refused_by(get(run, PROBE))
        record("cut.json removed (the user's `sudo rm`)", "served again", str(codes3),
               codes3[1] == "DNS_FAILED")
        # unreadable cut file = sticky cut
        (run.dir / "state" / "cut.json").write_text("{not json")
        st, xc = refused_by(get(run, "http://example.com/"))
        time.sleep(1.2)
        status = run.status()
        (run.dir / "state" / "cut.json").unlink()
        record("cut.json unreadable", "503 CUT (CUT_UNREADABLE, fails closed)",
               f"{st} {xc}, status cut={status.get('cut')}", st == 503 and xc == "CUT"
               and (status.get("cut") or {}).get("reason") == "CUT_UNREADABLE")
    finally:
        run.stop()


def s_cut_hosts_spike():
    run = Run("s7-hosts", hosts_per_hour=2).start()
    try:
        codes = [refused_by(get(run, f"http://{n}/"))[1] for n in ("localtest.me", "127.0.0.1.nip.io",
                                                                       "10.0.2.2.nip.io")]
        cut = run.cut()
        last = new_lines(run, 2, want=1)
        after = refused_by(get(run, PROBE))
        record("too many distinct hosts: 3 hosts, hosts_per_hour 2",
               "3rd host cuts (HOSTS_HOUR): its connection closes (no answer, log CUT); then 503 CUT",
               f"{codes}; 3rd log={verdicts(last)}; cut={cut.get('reason') if cut else None}; next {after}",
               codes[-1] is None and verdicts(last) == ["CUT"] and cut and cut["reason"] == "HOSTS_HOUR"
               and after == (503, "CUT"))
    finally:
        run.stop()
    run = Run("s8-spike", spike_requests_10s=5).start()
    try:
        codes = [refused_by(get(run, "http://127.0.0.1/"))[1] for _ in range(6)]
        cut = run.cut()
        last = new_lines(run, 5, want=1)
        after = refused_by(get(run, PROBE))
        record("request spike: 6 requests in 10 s, spike_requests_10s 5",
               "6th cuts (REQUEST_SPIKE): its connection closes (log CUT); then 503 CUT",
               f"{codes}; 6th log={verdicts(last)}; cut={cut.get('reason') if cut else None}; next {after}",
               codes[-1] is None and verdicts(last) == ["CUT"] and cut and cut["reason"] == "REQUEST_SPIKE"
               and after == (503, "CUT"))
    finally:
        run.stop()
    reasons = []
    for i in range(3):
        run = Run("s9-restarts", max_seconds=30, restarts_per_hour=2).start()
        time.sleep(0.5)
        run.stop()
        cut = run.cut()
        reasons.append(cut.get("reason") if cut else None)
    record("restart loop: 3 starts, restarts_per_hour 2", "3rd start cuts (RESTARTS)", str(reasons),
           reasons == [None, None, "RESTARTS"])
    run = Run("s9b-bytespike", spike_bytes_10min=3000).start()
    try:
        before = len(run.log_lines())
        r = tunnel(run, "www.rfc-editor.org:443", request=b"GET /rfc/rfc2606.txt HTTP/1.1\r\nHost: www.rfc-editor.org\r\n\r\n")
        cut = run.cut()
        record("traffic spike: rfc2606.txt with spike_bytes_10min 3000", "cut BYTE_SPIKE mid-download",
               f"log={verdicts(new_lines(run, before))}; cut={cut.get('reason') if cut else None}",
               cut and cut["reason"] == "BYTE_SPIKE" and verdicts(new_lines(run, before)) == ["CUT"])
    finally:
        run.stop()


def s_busy_cid():
    run = Run("s10-busy", connections_per_vm=2).start()
    try:
        held = [connect(run), connect(run)]
        time.sleep(0.3)
        s = connect(run)
        s.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        st, xc = refused_by(read_all(s))
        s.close()
        for h in held:
            h.close()
        record("connections_per_vm 2: a 3rd open connection", "503 BUSY at once", f"{st} {xc}",
               st == 503 and xc == "BUSY")
    finally:
        run.stop()
    run = Run("s11-cid", test_cid=100).start()
    try:
        s = connect(run)
        try:
            s.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        except OSError:
            pass
        data = read_all(s)
        s.close()
        time.sleep(0.3)
        lines = run.log_lines()
        record("a connection from CID 100 (the workshop's range) to a proxy for CID 200", "closed, 0 bytes, REFUSED_CID",
               f"{len(data)} B {data[:40]!r}; log={[(l['verdict'], l.get('count'), l['cid']) for l in lines]}",
               (not data or data.startswith(b"<<")) and lines and lines[-1]["verdict"] == "REFUSED_CID")
    finally:
        run.stop()


def s_log():
    cfg = dict(log_cap_bytes=10000, connections_total=1, connections_per_vm=1, url_max=64, cut_hours=0.005)
    run = Run("s12-logcap", **cfg).start()
    try:
        codes = []
        for i in range(12):
            codes.append(refused_by(get(run, f"http://127.0.0.{i % 2 + 1}.nip.io/"))[1])
            if codes[-1] == "CUT":
                break
        size = sum(p.stat().st_size for p in (run.dir / "log").glob("requests-*.jsonl"))
        cut = run.cut()
        record("log cap 10000 B (reserve 8448 B): requests until the cap", "LOG_CAP cut, file stays under the cap",
               f"{codes}; log {size} B; cut={cut.get('reason') if cut else None}",
               cut and cut["reason"] == "LOG_CAP" and size <= 10000 and codes[-1] == "CUT")
        time.sleep(20)   # the cut (18 s) lifts, the day stays shut
        st, xc = refused_by(get(run, PROBE))
        status = run.status()
        record("after the LOG_CAP cut lifted (18 s)", "still 503 CUT LOG_CAP until midnight",
               f"{st} {xc}; cut.json present={run.cut() is not None}; status cut={status.get('cut', {}) and status['cut'].get('reason')}",
               st == 503 and xc == "CUT" and (status.get("cut") or {}).get("reason") == "LOG_CAP")
        run.stop()
        run.start()
        st, xc = refused_by(get(run, PROBE))
        record("restart with today's log full", "still 503 CUT (LOG_CAP read from the file size)", f"{st} {xc}",
               st == 503 and xc == "CUT")
    finally:
        run.stop()
    run = Run("s13-logbroken").start()
    try:
        get(run, PROBE)
        new_lines(run, 0, want=1)
        logfile = next((run.dir / "log").glob("requests-*.jsonl"))
        logfile.chmod(0o444)
        r1 = refused_by(get(run, PROBE))
        time.sleep(1.3)
        r2 = refused_by(get(run, PROBE))
        status = run.status()
        ev = [e["event"] for e in run.events()]
        logfile.chmod(0o644)
        record("request log unwritable (chmod 444)", "that request answered, then 503 OFF log_unwritable; event",
               f"{r1} then {r2}; off_by={status['off_by']}; events={ev}",
               r2 == (503, "OFF") and status["off_by"] == "log_unwritable" and "log_unwritable" in ev)
    finally:
        run.stop()


def main():
    which = sys.argv[1:] or ["main", "deny", "size", "rate", "kill", "cut", "hosts", "busy", "log"]
    table = {"main": s_main, "deny": s_deny, "size": s_size_budget, "rate": s_rate, "kill": s_kill,
             "cut": s_cut_blocked, "hosts": s_cut_hosts_spike, "busy": s_busy_cid, "log": s_log}
    try:
        for name in which:
            try:
                table[name]()
            except Exception as exc:
                record(f"scenario {name}", "runs", f"crashed: {exc!r}", False)
    finally:
        for p in PROCS:
            if p.poll() is None:
                p.kill()
    left = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "^/usr/bin/python3 -I .*netproxy.py serve"],
                          capture_output=True, text=True)
    print(json.dumps({"summary": {"cases": len(RESULTS), "passed": sum(r["pass"] for r in RESULTS),
                                  "failed": [r["case"] for r in RESULTS if not r["pass"]],
                                  "proxies_left": left.stdout.split()}}), flush=True)
    (BASE / f"results-{'-'.join(which)}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in RESULTS))


if __name__ == "__main__":
    main()
