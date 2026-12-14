#!/usr/bin/python3 -I
"""M42 live test, part 1 (docs/m42.md §9 "Live test"): run on the G16 as ych, in ~/aether-net-test/run2 only
(or the folder NET_LIVETEST_DIR names, under ~/aether-net-test), with netproxy.py (the worktree's),
netproxy.shipped.json (scripts/g16/netproxy.json) and a test CA made there first: `python3 -I netproxy.py init-ca
--config ca-master/test.json` (a test config whose paths are all under ca-master/). Delete every
state/ca/private and state/certs folder afterwards.

usage: python3 -I net_livetest.py [main deny size rate kill cut hosts busy log own ownbox a1 hairpin ownstale regress limits]

12-14: every proxy now learns the household's own public address before it serves anything (docs/m42.md §2.2),
from the four IP-echo services of the shipped config: Run.start waits for that. `own` and `ownbox` test the
learner itself (`ownbox`: the same inside a transient `systemd-run --user` unit with the service's seccomp filter
and address-family restriction). The address is never printed or stored by this harness: the one place that
needs it (does any file hold it? is a literal blanked in the log?) asks a service itself, keeps the answer in
memory and reports only yes or no.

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

BASE = Path.home() / "aether-net-test" / (os.environ.get("NET_LIVETEST_DIR") or "run2")
SERVICES = ["https://api.ipify.org/", "https://icanhazip.com/", "https://checkip.amazonaws.com/",
            "https://ifconfig.me/ip"]
# the unit's own guards that need no root (scripts/g16/aether-net.service); IPAddressDeny needs root
SANDBOX = ["NoNewPrivileges=yes", "SystemCallFilter=@system-service", "SystemCallErrorNumber=EPERM",
           "SystemCallArchitectures=native", "RestrictAddressFamilies=AF_UNIX AF_INET AF_VSOCK AF_NETLINK",
           "LockPersonality=yes", "MemoryDenyWriteExecute=yes", "RestrictRealtime=yes", "RestrictNamespaces=yes",
           "RestrictSUIDSGID=yes", "TasksMax=64", "LimitNOFILE=1024"]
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
    def __init__(self, name, max_seconds=300, test_cid=CID, learn=True, sandbox=False, hosts=None, **cfg):
        self.name = name
        # 12-14 (live test 2): a hosts file bind-mounted over /etc/hosts (bwrap, no root): a name the proxy
        # resolves to the household's own address with no DNS query to anyone, and echo services that can be
        # made unreachable and back while the proxy runs (the file is rewritten in place)
        self.hosts = hosts
        self.learn = learn        # wait until the proxy knows its own public address (else it serves nothing)
        self.sandbox = sandbox    # run it in a transient user unit with the service's seccomp and family guards
        self.unit = f"aether-net-test-{name}-{os.getpid()}"
        self.learned_in = None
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
        argv = [PY, "-I", str(PROXY), "serve", "--test", "--config", str(self.cfg_path),
                "--max-seconds", str(self.max_seconds), "--listen", f"unix:{self.sock}",
                "--test-cid", str(self.test_cid)]
        if self.hosts:
            argv = ["bwrap", "--bind", "/", "/", "--ro-bind", str(self.hosts), "/etc/hosts", "--dev", "/dev",
                    "--proc", "/proc", "--die-with-parent"] + argv
        if self.sandbox:
            argv = (["systemd-run", "--user", "--wait", "--collect", "--quiet", "--pipe", f"--unit={self.unit}"]
                    + [arg for prop in SANDBOX for arg in ("-p", prop)] + argv)
        started = time.monotonic()
        self.proc = subprocess.Popen(argv, stdout=out, stderr=out, stdin=subprocess.DEVNULL)
        PROCS.append(self.proc)
        with open(BASE / "pids", "a") as fh:
            fh.write(f"{self.proc.pid}\n")
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.name}: proxy exited {self.proc.returncode}: "
                                   + (self.dir / "serve.log").read_text()[-500:])
            time.sleep(0.1)
        else:
            raise RuntimeError(f"{self.name}: no socket")
        if not self.learn:
            return self
        for _ in range(450):   # a cold lookup through the router can stall for 5-10 s
            try:
                if (self.status().get("own_address") or {}).get("state") == "known":
                    self.learned_in = round(time.monotonic() - started, 2)
                    return self
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        raise RuntimeError(f"{self.name}: the proxy did not learn its own address in 45 s: "
                           f"{json.dumps(self.status().get('own_address'))}")

    def stop(self):
        if self.hosts and self.proc and self.proc.poll() is None:
            # bwrap does not pass SIGTERM on (its child would die of SIGKILL, without its stop event)
            try:
                kids = Path(f"/proc/{self.proc.pid}/task/{self.proc.pid}/children").read_text().split()
            except OSError:
                kids = []
            for kid in kids:
                try:
                    os.kill(int(kid), signal.SIGTERM)
                except OSError:
                    pass
            try:
                self.proc.wait(8)
            except subprocess.TimeoutExpired:
                pass
        if self.sandbox and self.proc and self.proc.poll() is None:
            subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True, timeout=20)
            try:
                self.proc.wait(8)
            except subprocess.TimeoutExpired:
                pass
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        return self.proc.returncode if self.proc else None

    def log_lines(self, own=False):
        """Complete lines only (the proxy may be appending one right now): the guest's, or (``own``) the
        proxy's own requests to the IP-echo services."""
        out = []
        for path in sorted((self.dir / "log").glob("requests-*.jsonl")):
            text = path.read_text()
            complete = text[:text.rfind("\n") + 1]
            out += [json.loads(line) for line in complete.splitlines() if line.strip()]
        return [line for line in out if bool(line.get("own")) == own]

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


_HIDE = []   # the household's address, in memory only while s_own runs: never printed, never in a result file


def record(case, expected, actual, ok, **more):
    row = {"case": case, "expected": expected, "actual": actual, "pass": bool(ok), **more}
    if _HIDE:   # 12-14 (review): a case that fails because the proxy leaked the address must not leak it here
        text = json.dumps(row)
        for value in _HIDE:
            text = text.replace(value, "<LEAKED>")
        row = json.loads(text)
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
        record("status.json after s1", "state on, counts, own address known", json.dumps({k: st[k] for k in
               ("state", "today", "own_address", "connections")}),
               st["state"] == "on" and st["own_address"]["state"] == "known" and "deny" not in st)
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
        manual = run.status()["own_address"].get("manual")
        record("status.json: the manual list as a count, never as addresses", f"manual {len(addresses)}, no address",
               f"manual {manual}", manual == len(addresses)
               and not any(a in json.dumps(run.status()) for a in addresses))
    finally:
        run.stop()
    setup_guard()


def setup_guard():
    """The A1 guard (12-14): net-setup.sh runs `check-config --service`. The shipped config (deny_addresses empty,
    four echo services) passes; a config that could not learn the own address stops A1."""
    shipped = BASE / "netproxy.shipped.json"
    cc = subprocess.run([PY, "-I", str(PROXY), "check-config", "--service", "--config", str(shipped)],
                        capture_output=True, text=True)
    record("net-setup.sh A1 check on the shipped netproxy.json (check-config --service; deny_addresses is empty)",
           "exit 0", f"exit {cc.returncode}: {cc.stdout.strip()[-60:]}", cc.returncode == 0)
    thin = BASE / "netproxy.thin.json"
    config = json.loads(shipped.read_text())
    config["own_address_services"] = SERVICES[:2]
    thin.write_text(json.dumps(config))
    bad = subprocess.run([PY, "-I", str(PROXY), "check-config", "--service", "--config", str(thin)],
                         capture_output=True, text=True)
    record("the same with two echo services only", "exit 2 (stops A1): fewer than 3",
           f"exit {bad.returncode}: {(bad.stderr.strip().splitlines() or ['(none)'])[-1][:90]}",
           bad.returncode == 2 and "own_address_services has fewer than 3" in bad.stderr)
    thin.unlink()


def _own_address_in_memory():
    """This household's public address, for two yes/no checks only. Never printed, never written."""
    ctx = ssl.create_default_context()
    with socket.create_connection(("icanhazip.com", 443), timeout=20) as raw:
        with ctx.wrap_socket(raw, server_hostname="icanhazip.com") as tls:
            tls.sendall(b"GET / HTTP/1.1\r\nHost: icanhazip.com\r\nUser-Agent: netproxy-own-address/1\r\n"
                        b"Accept: text/plain\r\nConnection: close\r\n\r\n")
            body = parse(read_all(tls))[2]
    text = body.decode("ascii").strip()
    socket.inet_aton(text)
    return text


def _files_holding(folder, needle):
    return [str(p.relative_to(folder)) for p in sorted(folder.rglob("*")) if p.is_file() and needle in p.read_bytes()]


def s_own(sandbox=False):
    """The own-address learner against the four real services (docs/m42.md §2.2)."""
    tag = "sandboxed (systemd-run --user: seccomp @system-service, no AF_INET6): " if sandbox else ""
    for name in ("s15-ownbox",) if sandbox else ("s14-own", "s16-own-unknown"):
        shutil.rmtree(BASE / name, ignore_errors=True)   # these cases count lines and requests: start empty
    run = Run("s15-ownbox" if sandbox else "s14-own", sandbox=sandbox, max_seconds=120).start()
    try:
        st = run.status()
        own = st["own_address"]
        record(tag + "start: the proxy learns its own public address before it serves",
               "state on; own address known, at least 2 of 4 agreed",
               f"state {st['state']}, own {own['state']}, {own['agreed']} of {own['asked']} agreed, "
               f"{own['answered']} answered, kept {own['kept']}, learned {run.learned_in} s after the start",
               st["state"] == "on" and own["state"] == "known" and own["agreed"] >= 2 and own["kept"] == 1)
        lines = run.log_lines(own=True)
        record(tag + "the learner's requests in the log", "one line per service: own true, no CID, GET, 443",
               str([(l["host"], l["status"], l["verdict"], l["ms"]) for l in lines]),
               sorted(l["host"] for l in lines) == sorted(u.split("/")[2] for u in SERVICES)
               and all(l["own"] is True and l["cid"] is None and l["method"] == "GET" and l["port"] == 443
                       for l in lines) and sum(l["verdict"] == "ok" for l in lines) >= 2)
        resp = get(run, "http://example.com/")
        status, _ = refused_by(resp)
        time.sleep(1.3)   # status.json is written by the ticker
        st = run.status()
        record(tag + "GET http://example.com/ once the address is known", "200; today counts 1 request, 1 host",
               f"{status}; today requests {st['today']['requests']}, hosts {st['today']['hosts']}, "
               f"bytes_out {st['today']['bytes_out']}",
               status == 200 and st["today"]["requests"] == 1 and st["today"]["hosts"] == 1)
        if sandbox:
            show = subprocess.run(["systemctl", "--user", "show", run.unit, "-p", "NoNewPrivileges", "-p",
                                   "SystemCallFilter", "-p", "RestrictAddressFamilies", "-p", "MainPID"],
                                  capture_output=True, text=True).stdout
            pid = next((l.split("=", 1)[1] for l in show.splitlines() if l.startswith("MainPID=")), "")
            proc = Path(f"/proc/{pid}/status").read_text() if pid.isdigit() else ""
            seccomp = next((l.split()[1] for l in proc.splitlines() if l.startswith("Seccomp:")), None)
            nnp = next((l.split()[1] for l in proc.splitlines() if l.startswith("NoNewPrivs:")), None)
            record(tag + "the guards are in force on the proxy's process", "Seccomp 2, NoNewPrivs 1, no AF_INET6",
                   f"Seccomp {seccomp}, NoNewPrivs {nnp}; " + " ".join(l for l in show.splitlines()
                                                                       if l.startswith("RestrictAddressFamilies")),
                   seccomp == "2" and nnp == "1" and "AF_INET6" not in show.split("RestrictAddressFamilies=")[-1]
                   .splitlines()[0])
            return run
        before = len(run.log_lines())
        codes = [refused_by(get(run, "http://icanhazip.com/"))]
        for target in ("api.ipify.org:443", "ipv4.icanhazip.com:443"):
            r = tunnel(run, target)
            codes.append((r["connect"], refused_by(r["resp"])[1]))
        v = verdicts(new_lines(run, before, want=3))
        record("the echo services are refused to the guest (it cannot use them up)", "403 RESERVED_HOST x3, no lookup",
               f"{codes}; log={v}; own lines still {len(run.log_lines(own=True))}",
               codes == [(403, "RESERVED_HOST")] * 3 and v == ["RESERVED_HOST"] * 3)
        # a literal of the household's own address: refused before any lookup or connection (nothing leaves the
        # machine), and blanked in the log. The address is in this process's memory only.
        address = _own_address_in_memory()
        _HIDE.append(address)
        before = len(run.log_lines())
        st1 = refused_by(get(run, f"http://{address}/"))
        r = plain(run, f"CONNECT {address}:443 HTTP/1.1\r\nHost: {address}:443\r\n\r\n".encode())
        st2 = refused_by(r)
        lines = new_lines(run, before, want=2)
        blanked = [l.get("host") == "<own-address>" for l in lines]   # yes or no: never the host itself
        record("the household's own address as an IP literal (GET and CONNECT)",
               "403 HOST_SYNTAX x2; the log line says <own-address>",
               f"{st1}, {st2}; log lines {len(lines)}, host blanked in {sum(blanked)}",
               st1 == (403, "HOST_SYNTAX") and st2 == (403, "HOST_SYNTAX") and blanked == [True, True])
        run.stop()
        holding = _files_holding(run.dir, address.encode())
        record("is the address in any file of the run (log, events, status, state, serve.log, config)?", "in none",
               f"{len(holding)} files" + (f": {holding}" if holding else ""), not holding)
        address = None
    finally:
        run.stop()
    # nothing to ask: three names that do not exist stand in for "every service is down"
    dead = [f"https://nxdomain-probe-{c}.example.com/" for c in "abc"]
    run = Run("s16-own-unknown", learn=False, max_seconds=60, own_address_services=dead).start()
    try:
        for _ in range(250):   # the round is over when every lookup has failed (one can stall for 5-10 s)
            if run.status()["own_address"]["failures"]:
                break
            time.sleep(0.1)
        st, xc = refused_by(resp := get(run, "http://example.com/"))
        time.sleep(1.3)
        status = run.status()
        lines = run.log_lines(own=True)
        record("no echo service answers (three NXDOMAIN names)", "503 OFF own_address_unknown; nothing served",
               f"{st} {xc}; body names it: {b'own_address_unknown' in resp}; status {status['state']} "
               f"off_by={status['off_by']} own={status['own_address']['state']} failures="
               f"{status['own_address']['failures']}; own log={sorted(set(verdicts(lines)))}; "
               f"today requests {status['today']['requests']}",
               st == 503 and xc == "OFF" and b"own_address_unknown" in resp and status["state"] == "off"
               and status["off_by"] == "own_address_unknown" and status["own_address"]["state"] == "unknown"
               and set(verdicts(lines)) == {"DNS_FAILED"} and status["today"]["requests"] == 0)
    finally:
        run.stop()
    setup_guard()
    return run


def s_ownbox():
    return s_own(sandbox=True)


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
    run = Run("s4-rate", host_rate=0.01, host_burst=3, requests_per_minute=5).start()   # 12-14: 0.2 refilled during 10 s lookups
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
        # learn=False: the third start is cut at once, and a cut proxy asks nobody (so it never "learns")
        run = Run("s9-restarts", max_seconds=30, restarts_per_hour=2, learn=False).start()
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
        run.learn = False   # shut until midnight: the learner asks nobody while a cut holds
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


# ---------------------------------------------------------------- 12-14 live test 2: the learner on the G16

HAIRPIN = "hairpin-probe.example.com"   # only ever in the run's own hosts file, never asked of any DNS server
DOWN = "192.0.2.10"                     # TEST-NET-1: the proxy refuses it (PRIVATE_ADDRESS), nothing is sent


def _hosts_text(extra):
    # the proxy looks names up as FQDNs ("name."): glibc's files backend needs that spelling as an alias
    return Path("/etc/hosts").read_text() + "".join(f"{ip} {name} {name}.\n" for ip, name in extra)


def _write_in_place(path, text):
    """Rewrite the bind-mounted hosts file without a new inode (the mount points at the inode)."""
    with open(path, "r+") as fh:
        fh.seek(0)
        fh.write(text)
        fh.truncate()


def _wait_own(run, want, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if run.status()["own_address"]["state"] == want:
                return True
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.25)
    return False


def a1_precheck(config_path):
    """net-setup.sh A1's checks before its first change, run as ych (no root): the script's own lines from
    `proxy)` up to its first step, with the root-only lines left out (`id -u` = 0, runuser to the owner: this
    already is the owner)."""
    script = (BASE / "net-setup.sh").read_text().splitlines()
    head = [l for l in script[script.index("set -euo pipefail"):script.index('case "$STEP" in')]
            if not l.startswith(("[ \"$(id -u)\"", "OWNER=", "[ \"$OWNER\"", "[ $# -ge 1 ]", "STEP=", "shift"))]
    start = script.index("proxy)") + 1
    end = next(i for i in range(start, len(script)) if script[i].strip().startswith('step "A1 1/6'))
    body = [l.replace('runuser -u "$OWNER" -- ', "") for l in script[start:end]]
    text = "\n".join([f"OWNER={os.environ.get('USER', 'ych')}", "set -- \"$@\""] + head + body + ["echo A1-PRECHECK-OK"])
    return subprocess.run(["bash", "-c", text, "a1", str(BASE / "netproxy.py"), str(config_path),
                           str(BASE / "aether-net.service")], capture_output=True, text=True, cwd=BASE)


def s_a1():
    """The shipped config through net-setup.sh A1's own pre-checks (no root), and a config that cannot learn."""
    shipped = BASE / "netproxy.shipped.json"
    r = a1_precheck(shipped)
    record("net-setup.sh A1 pre-checks (its own lines, as ych) on the shipped netproxy.json",
           "pass (deny_addresses empty, four echo services)",
           f"exit {r.returncode}: {(r.stdout.strip().splitlines() or ['(none)'])[-1][:80]}"
           + (f" / {r.stderr.strip()[-120:]}" if r.returncode else ""),
           r.returncode == 0 and r.stdout.strip().endswith("A1-PRECHECK-OK"))
    thin = BASE / "netproxy.thin.json"
    config = json.loads(shipped.read_text())
    config["own_address_services"] = SERVICES[:2]
    thin.write_text(json.dumps(config))
    r = a1_precheck(thin)
    record("the same with two echo services only", "A1 stops before any change, own_address_services named",
           f"exit {r.returncode}: {(r.stderr.strip().splitlines() or ['(none)'])[-1][:110]}",
           r.returncode != 0 and "A1-PRECHECK-OK" not in r.stdout and "did not pass" in r.stderr
           and "own_address_services has fewer than 3" in r.stderr)
    thin.unlink()
    setup_guard()


def s_hairpin():
    """The household's own address asked for in every way a guest can, against the learner (docs/m42.md §2.2)."""
    shutil.rmtree(BASE / "s17-hairpin", ignore_errors=True)
    address = _own_address_in_memory()
    _HIDE.append(address)
    hosts = BASE / "s17-hosts"
    hosts.write_text(_hosts_text([(address, HAIRPIN)]))
    hosts.chmod(0o600)
    run = None
    try:
        run = Run("s17-hairpin", hosts=hosts, max_seconds=240).start()
        st = run.status()
        own = st["own_address"]
        record("hairpin run: the learner learns at start (shipped four services, inside bwrap with a hosts file)",
               "state on; known, at least 2 of 4 agreed",
               f"state {st['state']}, own {own['state']}, {own['agreed']} of {own['asked']} agreed, kept "
               f"{own['kept']}, learned {run.learned_in} s after the start",
               st["state"] == "on" and own["state"] == "known" and own["agreed"] >= 2)
        text = json.dumps(st)
        record("status.json says known, without the address", "no dotted quad of it, no dashed form",
               f"own_address keys {sorted(own)}; address in status: {address in text or address.replace('.', '-') in text}",
               address not in text and address.replace(".", "-") not in text)

        def one(name, send, expect):
            before = len(run.log_lines())
            got = send()
            lines = new_lines(run, before)
            blanked = [l.get("host") for l in lines]
            ok = got == expect and verdicts(lines) == [expect[-1]] \
                and not any(address in json.dumps(l) or address.replace(".", "-") in json.dumps(l) for l in lines)
            record(name, " ".join(map(str, expect)) + "; the address blanked in the log",
                   f"{' '.join(map(str, got))}; log={verdicts(lines)} hosts={blanked}", ok,
                   detail=(lines[0].get("detail") if lines else None))

        def via_tunnel(target, request=None):
            r = tunnel(run, target, request=request)
            if r["connect"] != 200:
                return (r["connect"], refused_by(r["resp"])[1])
            return (r["connect"], r["tls"].split()[0]) + refused_by(r["resp"])

        a, dashed = address, address.replace(".", "-")
        # literals: never served (HOST_SYNTAX), wrong ports first (PORT)
        one("GET http://<WAN>/ (literal, port 80)", lambda: refused_by(get(run, f"http://{a}/")), (403, "HOST_SYNTAX"))
        one("GET http://<WAN>:443/ (literal, port 443)", lambda: refused_by(get(run, f"http://{a}:443/")), (403, "PORT"))
        one("CONNECT <WAN>:443 (literal)", lambda: refused_by(plain(
            run, f"CONNECT {a}:443 HTTP/1.1\r\nHost: {a}:443\r\n\r\n".encode())), (403, "HOST_SYNTAX"))
        one("CONNECT <WAN>:80 (literal)", lambda: refused_by(plain(
            run, f"CONNECT {a}:80 HTTP/1.1\r\nHost: {a}:80\r\n\r\n".encode())), (403, "PORT"))
        # names that spell it: refused before any lookup (nothing about it leaves the machine)
        one("GET http://<WAN>.nip.io/ (a name that spells it)", lambda: refused_by(get(run, f"http://{a}.nip.io/")),
            (403, "OWN_ADDRESS"))
        one("CONNECT x-<WAN dashed>.sslip.io:443", lambda: refused_by(plain(
            run, f"CONNECT x-{dashed}.sslip.io:443 HTTP/1.1\r\nHost: x-{dashed}.sslip.io:443\r\n\r\n".encode())),
            (403, "OWN_ADDRESS"))
        # a public-looking name that resolves to it (the run's hosts file: no DNS query to anyone)
        one(f"GET http://{HAIRPIN}/ (resolves to <WAN>)", lambda: refused_by(get(run, f"http://{HAIRPIN}/")),
            (403, "OWN_ADDRESS"))
        one(f"GET http://{HAIRPIN}:443/", lambda: refused_by(get(run, f"http://{HAIRPIN}:443/")), (403, "PORT"))
        one(f"CONNECT {HAIRPIN}:80", lambda: refused_by(plain(
            run, f"CONNECT {HAIRPIN}:80 HTTP/1.1\r\nHost: {HAIRPIN}:80\r\n\r\n".encode())), (403, "PORT"))
        one(f"CONNECT {HAIRPIN}:443, then GET / inside the opened tunnel", lambda: via_tunnel(f"{HAIRPIN}:443"),
            (200, "ok", 403, "OWN_ADDRESS"))
        # ordinary sites still work
        before = len(run.log_lines())
        s1 = refused_by(get(run, "http://example.com/"))
        r = tunnel(run, "www.iana.org:443", request=b"GET /help/example-domains HTTP/1.1\r\nHost: www.iana.org\r\n"
                                                     b"Accept: text/html\r\n\r\n")
        s2 = parse(r["resp"])[0]
        v = verdicts(new_lines(run, before, want=2))
        record("ordinary sites: GET http://example.com/, CONNECT www.iana.org:443 GET /help/example-domains",
               "200, 200; log ok ok", f"{s1[0]}, tls={r['tls']} {s2}; log={v}",
               s1[0] == 200 and s2 == 200 and v == ["ok", "ok"])
        st = run.status()
        record("status after the hairpin cases", "on, known; the refusals counted as blocked, not as requests",
               f"state {st['state']}, own {st['own_address']['state']}; today requests {st['today']['requests']}, "
               f"blocked {st['today'].get('blocked')}", st["state"] == "on" and st["own_address"]["state"] == "known")
        run.stop()
        holding = [f for f in _files_holding(run.dir, address.encode()) + _files_holding(run.dir, dashed.encode())]
        record("is the address (dotted or dashed) in any file of the run?", "in none",
               f"{len(holding)} files" + (f": {holding}" if holding else ""), not holding)
    finally:
        if run:
            run.stop()
        hosts.unlink(missing_ok=True)
        address = None


def s_ownstale():
    """Echo services unreachable at start (closed), back (open), unreachable again until the agreement is older
    than own_address_max_age (closed, stale), back again (open). The run's hosts file points the four names at
    TEST-NET (refused by the proxy itself: nothing is sent) and back, while the proxy runs."""
    shutil.rmtree(BASE / "s18-stale", ignore_errors=True)
    names = [u.split("/")[2] for u in SERVICES]
    hosts = BASE / "s18-hosts"
    down, up = _hosts_text([(DOWN, n) for n in names]), _hosts_text([])
    hosts.write_text(down)
    run = None
    try:
        run = Run("s18-stale", hosts=hosts, learn=False, max_seconds=600, own_address_refresh=60,
                  own_address_max_age=120).start()
        for _ in range(200):
            if run.status()["own_address"]["failures"]:
                break
            time.sleep(0.1)
        resp = get(run, PROBE)
        st, xc = refused_by(resp)
        time.sleep(1.3)
        status = run.status()
        own_v = sorted(set(verdicts(run.log_lines(own=True))))
        record("echo services unreachable at start (their names -> TEST-NET)", "503 OFF own_address_unknown",
               f"{st} {xc}; body names it: {b'own_address_unknown' in resp}; off_by={status['off_by']}; "
               f"own log {own_v}; failures {status['own_address']['failures']}",
               st == 503 and xc == "OFF" and status["off_by"] == "own_address_unknown" and own_v == ["PRIVATE_ADDRESS"])
        _write_in_place(hosts, up)
        t0 = time.monotonic()
        known = _wait_own(run, "known", 90)
        took = round(time.monotonic() - t0, 1)
        codes = refused_by(get(run, PROBE))
        record("services back", "learns at the next retry (15-60 s), then serves",
               f"known={known} after {took} s; next request {codes}", known and codes[1] == "DNS_FAILED")
        learned = run.status()["own_address"]["learned"]
        _write_in_place(hosts, down)
        time.sleep(max(0.0, 100 - (time.time() - learned)))
        codes = refused_by(get(run, PROBE))
        record("services unreachable again, 100 s after the agreement (max_age 120)", "still served (known)",
               f"{codes}; own {run.status()['own_address']['state']}", codes[1] == "DNS_FAILED")
        stale = _wait_own(run, "stale", 60)
        age = round(time.time() - learned, 1)
        resp = get(run, PROBE)
        st, xc = refused_by(resp)
        time.sleep(1.3)
        status = run.status()
        ev = [e.get("what") for e in run.events() if e.get("event") == "own_address"]
        record("... until the agreement is older than own_address_max_age 120 s",
               "stale at ~120 s; 503 OFF own_address_stale; event lost",
               f"stale={stale} at {age} s; {st} {xc}; body names it: {b'own_address_stale' in resp}; "
               f"off_by={status['off_by']}; own events {ev}",
               stale and 119 <= age <= 125 and st == 503 and xc == "OFF" and status["off_by"] == "own_address_stale"
               and "lost" in ev)
        _write_in_place(hosts, up)
        t0 = time.monotonic()
        known = _wait_own(run, "known", 90)
        took = round(time.monotonic() - t0, 1)
        time.sleep(1.3)
        codes = refused_by(get(run, PROBE))
        status = run.status()
        record("services back again", "learns at the next retry (at most own_address_refresh 60 s), serves",
               f"known={known} after {took} s; next {codes}; state {status['state']} kept "
               f"{status['own_address']['kept']} changes {status['own_address']['changes']}",
               known and codes[1] == "DNS_FAILED" and status["state"] == "on")
    finally:
        if run:
            run.stop()
        hosts.unlink(missing_ok=True)


def s_regress():
    """The §12 negative cases that could regress with the learner in place, without any third party: literals,
    ports, local names, request shapes, POST, limits, switches, cuts (NXDOMAIN probes under example.com and a few
    fetches of example.com / www.iana.org only)."""
    run = Run("s19-regress", post_allow=[{"host": "example.com", "path": "/post", "max_body": 1024}]).start()
    try:
        def case(name, send, expect):
            before = len(run.log_lines())
            got = send()
            v = verdicts(new_lines(run, before))
            record(name, " ".join(map(str, expect)), f"{' '.join(map(str, got))} log={v}",
                   got == expect and v == [expect[-1]])

        for lit in ("192.168.0.1", "127.0.0.1", "10.0.2.2", "169.254.169.254", "[::1]", "[::ffff:127.0.0.1]",
                    "3232235769", "127.1", "0x7f.1", "192.168.0.249"):
            case(f"CONNECT {lit}:443", lambda: refused_by(plain(
                run, f"CONNECT {lit}:443 HTTP/1.1\r\nHost: {lit}:443\r\n\r\n".encode())), (403, "HOST_SYNTAX"))
            case(f"GET http://{lit}/", lambda: refused_by(get(run, f"http://{lit}/")), (403, "HOST_SYNTAX"))
        for target in ("192.168.0.249:8080", "127.0.0.1:8080", "example.com:80", "example.com:22", "192.168.0.1:80",
                       "example.com:8443"):
            case(f"CONNECT {target}", lambda: refused_by(plain(
                run, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())), (403, "PORT"))
        for url in ("http://192.168.0.249:8080/health", "http://127.0.0.1:8080/", "http://example.com:8080/",
                    "http://example.com:22/"):
            case(f"GET {url}", lambda: refused_by(get(run, url)), (403, "PORT"))
        hostname = socket.gethostname()
        for name in ("localhost", "foo.localhost", "printer.lan", "router.home.arpa", "nas.local", hostname,
                     f"{hostname}.lan", "metadata.google.internal"):
            case(f"GET http://{name}/", lambda: refused_by(get(run, f"http://{name}/")), (403, "HOST_SYNTAX"))
        case("CONNECT localhost:443", lambda: refused_by(plain(
            run, b"CONNECT localhost:443 HTTP/1.1\r\nHost: localhost:443\r\n\r\n")), (403, "HOST_SYNTAX"))
        case("GET https://example.com/ (absolute https)", lambda: refused_by(get(run, "https://example.com/")),
             (400, "BAD_REQUEST"))
        case("origin-form GET /", lambda: refused_by(plain(run, b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n")),
             (400, "BAD_REQUEST"))
        case("Host: 192.168.0.1 on GET http://example.com/", lambda: refused_by(
            get(run, "http://example.com/", host="192.168.0.1")), (400, "HOST_MISMATCH"))
        case("Transfer-Encoding: chunked", lambda: refused_by(
            get(run, "http://example.com/", headers=("Transfer-Encoding: chunked",))), (400, "BODY"))
        case("Upgrade: websocket", lambda: refused_by(
            get(run, "http://example.com/", headers=("Connection: Upgrade", "Upgrade: websocket"))), (403, "UPGRADE"))
        case("URL of 3000 characters", lambda: refused_by(get(run, "http://example.com/" + "a" * 3000)),
             (414, "URL_TOO_LONG"))
        case("user:pw@ in the URL", lambda: refused_by(get(run, "http://user:pw@example.com/", host="example.com")),
             (400, "BAD_REQUEST"))
        for name, req, expect in (
                ("POST https://example.com/anything (host allowlisted, path not)",
                 b"POST /anything HTTP/1.1\r\nHost: example.com\r\nContent-Length: 1\r\n\r\nx", (405, "METHOD")),
                ("POST https://example.com/post/../anything",
                 b"POST /post/../anything HTTP/1.1\r\nHost: example.com\r\nContent-Length: 1\r\n\r\nx", (405, "METHOD")),
                ("POST https://example.com/post, body 2000 B > max_body 1024",
                 b"POST /post HTTP/1.1\r\nHost: example.com\r\nContent-Length: 2000\r\n\r\n" + b"x" * 2000, (400, "BODY")),
                ("POST https://example.com/post without Content-Length",
                 b"POST /post HTTP/1.1\r\nHost: example.com\r\n\r\n", (400, "BODY")),
                ("PUT https://example.com/put", b"PUT /put HTTP/1.1\r\nHost: example.com\r\nContent-Length: 1\r\n\r\nx",
                 (405, "METHOD")),
                ("GET with a body", b"GET / HTTP/1.1\r\nHost: example.com\r\nContent-Length: 3\r\n\r\nabc", (400, "BODY"))):
            case(name, lambda: refused_by(tunnel(run, "example.com:443", request=req)["resp"]), expect)
        case("POST http://www.iana.org/ (not on the allowlist)", lambda: refused_by(
            get(run, "http://www.iana.org/", method="POST", body=b"x=1")), (405, "METHOD"))
        before = len(run.log_lines())
        r = tunnel(run, "example.com:443", sni="www.iana.org")
        v = verdicts(new_lines(run, before))
        record("CONNECT example.com:443, TLS SNI www.iana.org", "TLS refused, SNI_MISMATCH", f"tls={r['tls']}, log={v}",
               (r["tls"] or "").startswith(("SSL", "Conn")) and v == ["SNI_MISMATCH"])
        st = run.status()
        record("status after the negatives", "on, own address known, nothing served upstream",
               f"state {st['state']}, own {st['own_address']['state']}, today requests {st['today']['requests']}",
               st["state"] == "on" and st["own_address"]["state"] == "known")
    finally:
        run.stop()
    s_limits()


def s_limits():
    """The limits, switches and cuts of s_regress (example.com / www.iana.org and NXDOMAIN probes only)."""
    # limits
    run = Run("s19-size", max_response_bytes=4000).start()
    try:
        before = len(run.log_lines())
        r = tunnel(run, "www.iana.org:443", request=b"GET /help/example-domains HTTP/1.1\r\nHost: www.iana.org\r\n\r\n")
        lines = new_lines(run, before)
        record("oversize: www.iana.org/help/example-domains with max_response_bytes 4000", "cut, CUT_SIZE",
               f"guest got {len(r['resp'])} B; log={verdicts(lines)} bytes_in={lines[0].get('bytes_in') if lines else None}",
               verdicts(lines) == ["CUT_SIZE"] and len(r["resp"]) <= 5000)
    finally:
        run.stop()
    run = Run("s19-budget", daily_bytes_in=1500).start()
    try:
        before = len(run.log_lines())
        get(run, "http://example.com/")
        a = new_lines(run, before)
        before = len(run.log_lines())
        tunnel(run, "www.iana.org:443", request=b"GET /help/example-domains HTTP/1.1\r\nHost: www.iana.org\r\n\r\n")
        b = new_lines(run, before)
        before = len(run.log_lines())
        get(run, "http://example.com/")
        c = new_lines(run, before)
        time.sleep(1.3)
        st = run.status()
        d = refused_by(get(run, "http://example.com/"))
        record("daily_bytes_in 1500: example.com, www.iana.org, example.com, example.com",
               "ok; BUDGET at once (its response head is larger than the room left); BUDGET mid-stream, the day at "
               "exactly 1500; 503 BUDGET",
               f"{verdicts(a)} ({a[0].get('bytes_in') if a else None} B); {verdicts(b)} ({b[0].get('bytes_in') if b else None} B); "
               f"{verdicts(c)} ({c[0].get('bytes_in') if c else None} B); day {st['today']['bytes_in']}; {d}",
               verdicts(a) == ["ok"] and verdicts(b) == ["BUDGET"] and verdicts(c) == ["BUDGET"]
               and st["today"]["bytes_in"] == 1500 and d == (503, "BUDGET"))
    finally:
        run.stop()
    run = Run("s19-requests", requests_per_day=2).start()
    try:
        codes = [refused_by(get(run, PROBE))[1] for _ in range(3)]
        record("requests_per_day 2", "DNS_FAILED x2, then BUDGET", str(codes),
               codes == ["DNS_FAILED", "DNS_FAILED", "BUDGET"])
    finally:
        run.stop()
    s_rate()
    s_busy_cid()
    # switches
    run = Run("s19-kill").start()
    try:
        flag = run.dir / "flags" / "OFF"
        flag.touch()
        st, xc = refused_by(get(run, PROBE))
        time.sleep(1.3)
        record("flags/OFF", "503 OFF off_by flag", f"{st} {xc} off_by={run.status()['off_by']}",
               (st, xc) == (503, "OFF") and run.status()["off_by"] == "flag")
        flag.unlink()
        time.sleep(1.3)
        codes = refused_by(get(run, PROBE))
        record("flag removed", "served again", str(codes), codes[1] == "DNS_FAILED")
        root = Path(run.config["root_flag"])
        root.touch()
        st, xc = refused_by(get(run, PROBE))
        time.sleep(1.3)
        record("root flag", "503 OFF off_by root_flag", f"{st} {xc} off_by={run.status()['off_by']}",
               (st, xc) == (503, "OFF") and run.status()["off_by"] == "root_flag")
        root.unlink()
    finally:
        run.stop()
    # cuts, by policy refusals that never leave the machine
    run = Run("s19-cut", blocked_per_10min=3, cut_hours=0.01).start()
    try:
        codes = [refused_by(get(run, f"http://{n}/"))[1] for n in ("127.0.0.1", "10.0.2.2", "192.168.0.1", "127.1")]
        time.sleep(0.3)
        cut = run.cut()
        after = refused_by(get(run, PROBE))
        record("4 policy refusals, blocked_per_10min 3", "cut BLOCKED, not sticky; then 503 CUT",
               f"{codes}; cut={ {k: cut.get(k) for k in ('reason', 'sticky')} if cut else None}; {after}",
               cut and cut["reason"] == "BLOCKED" and not cut["sticky"] and after == (503, "CUT"))
        time.sleep(38)
        codes2 = refused_by(get(run, PROBE))
        record("the first cut lifts by itself (36 s)", "served again", str(codes2), codes2[1] == "DNS_FAILED")
    finally:
        run.stop()
    run = Run("s19-hosts", hosts_per_hour=2).start()
    try:
        codes = [refused_by(get(run, f"http://nxdomain-probe-{c}.example.com/"))[1] for c in "xyz"]
        cut = run.cut()
        after = refused_by(get(run, PROBE))
        record("3 distinct hosts, hosts_per_hour 2", "3rd cuts HOSTS_HOUR; then 503 CUT",
               f"{codes}; cut={cut.get('reason') if cut else None}; {after}",
               cut and cut["reason"] == "HOSTS_HOUR" and after == (503, "CUT"))
    finally:
        run.stop()
    run = Run("s19-logbroken").start()
    try:
        get(run, PROBE)
        new_lines(run, 0, want=1)
        logfile = next((run.dir / "log").glob("requests-*.jsonl"))
        logfile.chmod(0o444)
        get(run, PROBE)
        time.sleep(1.3)
        r2 = refused_by(get(run, PROBE))
        status = run.status()
        logfile.chmod(0o644)
        record("request log unwritable", "then 503 OFF log_unwritable", f"{r2}; off_by={status['off_by']}",
               r2 == (503, "OFF") and status["off_by"] == "log_unwritable")
    finally:
        run.stop()


def main():
    which = sys.argv[1:] or ["main", "deny", "size", "rate", "kill", "cut", "hosts", "busy", "log", "own", "ownbox"]
    table = {"main": s_main, "deny": s_deny, "size": s_size_budget, "rate": s_rate, "kill": s_kill,
             "cut": s_cut_blocked, "hosts": s_cut_hosts_spike, "busy": s_busy_cid, "log": s_log, "own": s_own,
             "ownbox": s_ownbox, "a1": s_a1, "hairpin": s_hairpin, "ownstale": s_ownstale, "regress": s_regress, "limits": s_limits}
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
