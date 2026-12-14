"""M42: the VM's filtering proxy on the G16 (src/aether/vm/netproxy.py, docs/m42.md §2).

Everything runs on the Mac with no network: lab upstream servers on 127.0.0.1 (http and TLS, the TLS one with a
lab CA), a scripted resolver, the proxy listening on tcp:127.0.0.1 with an injected peer CID, and 127.0.0.0/8
treated as public only through the constructor's lab_networks (never a config key). The CA and per-host
certificates are minted with the openssl CLI (OpenSSL 3 and LibreSSL alike); those tests skip without one.
"""

import errno
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import wait_until

from aether.network.firewall import is_public as firewall_is_public
from aether.vm import netproxy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src" / "aether" / "vm" / "netproxy.py"
G16 = ROOT / "scripts" / "g16"
OPENSSLS = [p for p in ("/opt/homebrew/bin/openssl", "/usr/bin/openssl") if os.path.exists(p)]
OPENSSL = OPENSSLS[0] if OPENSSLS else None
needs_openssl = unittest.skipUnless(OPENSSL, "no openssl CLI")
HOST = "lab.aether-test.net"
NOON = time.mktime((2027, 1, 15, 12, 0, 0, 0, 0, -1))   # local noon: hours can pass without a new day

_CAS: dict = {}


def lab_cas() -> dict:
    """Two CAs made once: the proxy's (the guest trusts it) and a lab upstream CA with a leaf for HOST."""
    if not _CAS:
        base = Path(tempfile.mkdtemp(prefix="netproxy-ca-"))
        proxy = np.CertStore(base / "proxy", OPENSSL)
        proxy.init_ca()
        upstream = np.CertStore(base / "upstream", OPENSSL)
        upstream.init_ca()
        upstream.mint(HOST, upstream.path(HOST))
        _CAS.update(base=base, proxy_dir=base / "proxy", proxy_ca=proxy.ca_crt, upstream_ca=upstream.ca_crt,
                    upstream_cert=upstream.path(HOST), upstream_key=upstream.leaf_key)
    return _CAS


def tearDownModule():
    if _CAS:
        shutil.rmtree(_CAS["base"], ignore_errors=True)


# ----------------------------------------------------------------------
# Lab upstreams
# ----------------------------------------------------------------------

class LabHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _record(self, body=b""):
        self.server.hits.append({"path": self.path, "command": self.command, "body": body,
                                 "headers": [(k.lower(), v) for k, v in self.headers.items()]})

    def _send(self, status, body, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        for name, value in extra:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self._record()
        path = self.path
        if path == "/big":
            return self._send(200, b"x" * 5000)
        if path == "/slow":
            self.send_response(200)
            self.end_headers()
            for _ in range(150):
                try:
                    self.wfile.write(b"y" * 100)
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.1)
            return
        if path == "/hang":
            time.sleep(3)
            return self._send(200, b"late")
        if path == "/continue":
            self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            return
        if path == "/switch":
            self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            return
        return self._send(200, b"hello from the lab", [("Set-Cookie", "id=1"), ("Alt-Svc", 'h3=":443"')])

    do_HEAD = do_GET

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._record(body)
        self._send(200, b"got %d" % len(body))


class LabServer:
    def __init__(self, tls: bool = False):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), LabHandler)
        self.server.hits = []
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(lab_cas()["upstream_cert"]), str(lab_cas()["upstream_key"]))
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.hits = self.server.hits
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class EchoUpstream:
    """Answers the first request, then echoes whatever else arrives: a two-way channel if the proxy allowed one."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.request = b""
        self.extra = bytearray()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        conn, _ = self.sock.accept()
        conn.settimeout(2)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                break
            buf += chunk
        head, _, after = buf.partition(b"\r\n\r\n")
        self.request = head + b"\r\n\r\n"
        self.extra += after
        conn.sendall(b"HTTP/1.1 200 OK\r\n\r\nfirst;")
        conn.settimeout(0.2)
        end = time.monotonic() + 1.2
        while time.monotonic() < end:
            try:
                data = conn.recv(4096)
            except socket.timeout:
                continue
            if not data:
                break
            self.extra += data
            conn.sendall(b"ECHO:" + data)
        conn.close()
        self.sock.close()


def recv_all(sock) -> bytes:
    out = b""
    while True:
        try:
            chunk = sock.recv(65536)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    return out


# ----------------------------------------------------------------------
# Pure functions
# ----------------------------------------------------------------------

class AddressTest(unittest.TestCase):

    ADDRESSES = ["127.0.0.1", "127.1.2.3", "10.1.2.3", "172.16.0.1", "172.31.255.255", "192.168.0.1",
                 "192.168.0.249", "192.168.0.120", "169.254.169.254", "100.64.0.1", "100.127.255.254", "0.0.0.0",
                 "0.1.2.3", "224.0.0.1", "239.255.255.250", "255.255.255.255", "240.0.0.1", "198.18.0.1",
                 "198.51.100.1", "203.0.113.5", "192.0.2.1", "::1", "::", "fe80::1", "fc00::1", "fd12:3456::1",
                 "ff02::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:8.8.8.8", "2002:c0a8:0101::1",
                 "2001:0:4136:e378:8000:63bf:3fff:fdd2", "2001:db8::1", "93.184.215.14", "1.1.1.1", "8.8.8.8",
                 "151.101.1.69", "208.80.154.224", "2606:4700:4700::1111", "2a00:1450:4001:830::200e"]

    def test_is_public_agrees_with_the_m9_firewall(self):
        self.assertGreaterEqual(len(self.ADDRESSES), 40)
        for address in self.ADDRESSES:
            with self.subTest(address=address):
                self.assertEqual(np.is_public(address), firewall_is_public(address))

    def test_nat64_is_refused_where_the_firewall_would_not(self):
        # 64:ff9b::/96 can carry a private IPv4 address through a DNS64/NAT64 gateway
        for address in ("64:ff9b::a00:1", "64:ff9b::7f00:1", "64:ff9b::808:808", "64:ff9b:1::1"):
            self.assertFalse(np.is_public(address), address)

    def test_host_syntax(self):
        good = {"example.com": "example.com", "EN.Wikipedia.ORG": "en.wikipedia.org", "a-b.c.example.net.":
                "a-b.c.example.net", "xn--bcher-kva.ch": "xn--bcher-kva.ch", HOST: HOST}
        for host, name in good.items():
            self.assertEqual(np.check_host(host), name)
        bad = ["localhost", "router", "printer.lan", "nas.local", "db.internal", "box.home.arpa", "x.localhost",
               "1.0.0.127.in-addr.arpa", "127.0.0.1", "127.1", "0x7f.1", "2130706433", "[::1]", "::1",
               "a..b.com", "-a.com", "a-.com", "a_b.com", "ex ample.com", "exämple.com", "a.b.com:80",
               "x" * 64 + ".com", "a." * 127 + "com", "", ".", "site.test", "thing.example", "x.onion", "1.2.3.4",
               "host.corp", "foo.g16"]
        for host in bad:
            with self.subTest(host=host):
                with self.assertRaises(np.Refuse) as caught:
                    np.check_host(host, ("g16",))
                self.assertEqual(caught.exception.code, "HOST_SYNTAX")

    def test_the_system_resolver_asks_for_an_fqdn_ipv4_only(self):
        with mock.patch.object(np.socket, "getaddrinfo", return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))] * 2) as lookup:
            self.assertEqual(np.system_resolve("example.com"), ["93.184.215.14"])
        args, kwargs = lookup.call_args
        self.assertEqual(args[0], "example.com.")   # the trailing dot: no search-domain expansion
        self.assertEqual(kwargs["family"], socket.AF_INET)
        with mock.patch.object(np.socket, "getaddrinfo", side_effect=socket.gaierror("NXDOMAIN")):
            with self.assertRaises(np.Refuse) as caught:
                np.system_resolve("nothing.example.com")
        self.assertEqual(caught.exception.code, "DNS_FAILED")


class ParserTest(unittest.TestCase):

    def parse(self, raw: bytes):
        return np.parse_head(raw)

    def test_a_good_head(self):
        method, target, headers = self.parse(b"GET http://example.com/a?b=1 HTTP/1.1\r\nHost: example.com\r\n"
                                             b"Accept:  text/html \r\n\r\n")
        self.assertEqual((method, target), ("GET", "http://example.com/a?b=1"))
        self.assertEqual(headers, [("host", "example.com"), ("accept", "text/html")])

    def test_smuggling_shapes_are_refused(self):
        cases = {
            "obs-fold": b"GET / HTTP/1.1\r\nHost: a.com\r\n x: folded\r\n\r\n",
            "space before colon": b"GET / HTTP/1.1\r\nHost : a.com\r\n\r\n",
            "duplicate host": b"GET / HTTP/1.1\r\nHost: a.com\r\nHost: b.com\r\n\r\n",
            "duplicate length": b"GET / HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\n",
            "duplicate te": b"GET / HTTP/1.1\r\nTransfer-Encoding: chunked\r\nTransfer-Encoding: x\r\n\r\n",
            "http/1.0": b"GET / HTTP/1.0\r\nHost: a.com\r\n\r\n",
            "h2 preface": b"PRI * HTTP/2.0\r\n\r\n",
            "two spaces": b"GET  / HTTP/1.1\r\n\r\n",
            "fragment": b"GET /a#b HTTP/1.1\r\n\r\n",
            "control in target": b"GET /a\x01 HTTP/1.1\r\n\r\n",
            "lowercase method": b"get / HTTP/1.1\r\n\r\n",
            "control in value": b"GET / HTTP/1.1\r\nX: a\x00b\r\n\r\n",
            "non-ascii value": b"GET / HTTP/1.1\r\nX: \xc3\xa4\r\n\r\n",
            "no colon": b"GET / HTTP/1.1\r\nHost\r\n\r\n",
        }
        for name, raw in cases.items():
            with self.subTest(name):
                with self.assertRaises(np.Refuse) as caught:
                    self.parse(raw)
                self.assertEqual(caught.exception.code, "BAD_REQUEST")

    def test_bare_lf_and_cr_are_refused_while_reading(self):
        for raw in (b"GET / HTTP/1.1\nHost: a.com\n\n", b"GET / HTTP/1.1\r\nHost: a.com\n\r\n\r\n",
                    b"GET / HTTP/1.1\r\nX: a\rb\r\n\r\n"):
            a, b = socket.socketpair()
            with a, b:
                b.sendall(raw)
                with self.assertRaises(np.Refuse) as caught:
                    np.read_head(a, 16384, time.monotonic() + 1)
                self.assertEqual(caught.exception.code, "BAD_REQUEST")

    def test_response_heads_lose_cookies_and_hop_by_hop(self):
        status, out, length = np.parse_response_head(
            b"HTTP/1.1 200 OK\r\nSet-Cookie: a=1\r\nset-cookie2: b\r\nAlt-Svc: h3\r\nConnection: keep-alive\r\n"
            b"Keep-Alive: 5\r\nContent-Length: 4\r\nContent-Type: text/plain\r\n\r\n")
        self.assertEqual((status, length), (200, 4))
        text = out.decode().lower()
        for gone in ("set-cookie", "alt-svc", "keep-alive", "connection: keep-alive"):
            self.assertNotIn(gone, text)
        self.assertIn("connection: close", text)
        self.assertTrue(out.endswith(b"\r\n\r\n"))
        _, out, length = np.parse_response_head(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
                                                b"Content-Length: 9\r\n\r\n")
        self.assertIsNone(length)
        self.assertNotIn(b"Content-Length", out)
        with self.assertRaises(np.Refuse):
            np.parse_response_head(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\n")
        with self.assertRaises(np.Refuse):
            np.parse_response_head(b"SSH-2.0-OpenSSH\r\n\r\n")


class ConfigTest(unittest.TestCase):

    def test_the_shipped_config_is_the_documented_defaults(self):
        shipped = json.loads((G16 / "netproxy.json").read_text())
        self.assertEqual(shipped, np.DEFAULTS)
        config = np.make_config(shipped)
        self.assertEqual(config["post_allow"], [])
        self.assertEqual(config["allowed_cids"], [[200, 215]])
        self.assertEqual(config["listen_port"], 3128)
        self.assertEqual(config["max_response_bytes"], 200 * 1024 * 1024)
        self.assertEqual(config["daily_bytes_in"], 2 * 1024 ** 3)
        self.assertEqual(config["daily_bytes_out"], 4 * 1024 * 1024)
        self.assertEqual((config["requests_per_day"], config["requests_per_hour"], config["requests_per_minute"]),
                         (5000, 1000, 120))
        self.assertEqual((config["connections_per_vm"], config["connections_total"], config["url_max"]), (8, 16, 2048))
        self.assertEqual(config["spike_bytes_10min"], 1024 * 1024 * 1024)

    def test_bad_configs(self):
        for raw in ({"lab_networks": ["127.0.0.0/8"]}, {"listen_port": "3128"}, {"allowed_cids": [[1, 5]]},
                    {"allowed_cids": []}, {"deny_addresses": ["nope"]}, {"post_allow": [{"host": "x.lan", "path": "/",
                    "max_body": 1}]}, {"post_allow": [{"host": "a.com", "path": "x", "max_body": 1}]},
                    {"post_allow": [{"host": "a.com", "path": "/s/../x", "max_body": 1}]},
                    {"post_allow": [{"host": "a.com", "path": "/s%2Fx", "max_body": 1}]},
                    {"post_allow": [{"host": "a.com", "path": "/s?q=1", "max_body": 1}]},
                    {"state_dir": "relative"}, {"tick": True}, {"version": 2}, {"requests_per_day": 1.5}):
            with self.subTest(raw=raw):
                with self.assertRaises(np.SetupError):
                    np.make_config(raw)

    def test_test_mode_keeps_away_from_the_service(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        good = np.make_config({"listen_port": 13128, "allowed_cids": [[123, 123]], "state_dir": str(tmp),
                               "log_dir": str(tmp)})
        np.check_test_config(good, tmp / "c.json", 600)
        for change, seconds in (({"listen_port": 3128}, 600), ({"state_dir": "/var/lib/aether-net"}, 600),
                                ({"log_dir": "/var/log/aether-net/x"}, 600), ({"allowed_cids": [[200, 215]]}, 600),
                                ({}, None), ({}, 7200)):
            with self.subTest(change=change, seconds=seconds):
                with self.assertRaises(np.SetupError):
                    np.check_test_config({**good, **change}, tmp / "c.json", seconds)
        with self.assertRaises(np.SetupError):
            np.check_test_config(good, np.DEFAULT_CONFIG, 600)

    def test_install_checks(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "c.json").write_text("{}")
        with self.assertRaises(np.SetupError) as caught:
            np.check_install(tmp / "p.py", tmp / "c.json")
        self.assertIn("can be written", str(caught.exception))
        with mock.patch.object(np.os, "geteuid", return_value=0):
            with self.assertRaises(np.SetupError):
                np.check_install(Path("/usr/bin/true"), Path("/etc/hosts"))


# ----------------------------------------------------------------------
# The proxy
# ----------------------------------------------------------------------

class ProxyCase(unittest.TestCase):
    cid = 201

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netproxy-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for name in ("netflag", "log", "state", "etc"):
            (self.tmp / name).mkdir()
        self.now = [NOON]
        self.answers = {HOST: ["127.0.0.1"]}
        self.lookups = []

    def resolver(self, host):
        self.lookups.append(host)
        answer = self.answers.get(host)
        if answer is None:
            raise np.Refuse("DNS_FAILED", "no such name")
        if answer and isinstance(answer[0], list):
            return answer.pop(0)
        return answer

    def config(self, **over):
        base = dict(listen_port=13128, state_dir=str(self.tmp / "state"), log_dir=str(self.tmp / "log"),
                    flag_dir=str(self.tmp / "netflag"), root_flag=str(self.tmp / "etc" / "OFF"),
                    openssl=OPENSSL or "/usr/bin/openssl", tick=0.1, head_timeout=2.0, idle_timeout=2.0,
                    request_timeout=20.0, host_burst=1000, host_rate=1000.0, spike_requests_10s=1000,
                    blocked_per_10min=1000)
        base.update(over)
        return np.make_config(base)

    def make(self, start=True, lab=True, http=None, tls=None, upstream_context=None, own=frozenset(), **over):
        if start and not OPENSSL:
            self.skipTest("no openssl CLI")
        if OPENSSL and not (self.tmp / "state" / "ca").exists():
            shutil.copytree(lab_cas()["proxy_dir"] / "ca", self.tmp / "state" / "ca")
        if upstream_context is None and OPENSSL:
            upstream_context = ssl.create_default_context(cafile=str(lab_cas()["upstream_ca"]))
            upstream_context.set_alpn_protocols(["http/1.1"])
        proxy = np.Proxy(self.config(**over), resolver=self.resolver, peer_cid=lambda sock, addr: self.cid,
                         listen="tcp:127.0.0.1:0", lab_networks=("127.0.0.0/8",) if lab else (), own_addresses=own,
                         upstream_ports={80: http.port if http else 9, 443: tls.port if tls else 9},
                         upstream_context=upstream_context, clock=lambda: self.now[0])
        if start:
            proxy.start()
            self.addCleanup(proxy.stop)
        return proxy

    def lab(self, tls=False):
        server = LabServer(tls)
        self.addCleanup(server.close)
        return server

    def send(self, proxy, data: bytes, timeout=8) -> bytes:
        with socket.create_connection(proxy.address, timeout=timeout) as sock:
            sock.sendall(data)
            return recv_all(sock)

    def get(self, proxy, path="/", host=HOST, extra="", target=None) -> bytes:
        target = target or f"http://{host}{path}"
        return self.send(proxy, f"GET {target} HTTP/1.1\r\nHost: {host}\r\n{extra}\r\n".encode())

    def guest_context(self, alpn=("http/1.1",)):
        context = ssl.create_default_context(cafile=str(lab_cas()["proxy_ca"]))
        context.verify_flags |= ssl.VERIFY_X509_STRICT   # as Python 3.13+ (the guest's) does by default
        if alpn:
            context.set_alpn_protocols(list(alpn))
        return context

    def tunnel(self, proxy, host=HOST, sni="same", context=None, connect=None):
        sock = socket.create_connection(proxy.address, timeout=8)
        sock.sendall((connect or f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1)   # byte by byte: no TLS byte may be eaten here
            if not chunk:
                break
            head += chunk
        if not head.startswith(b"HTTP/1.1 200"):
            head += recv_all(sock)
            sock.close()
            return head, None
        context = context or self.guest_context()
        return head, context.wrap_socket(sock, server_hostname=host if sni == "same" else sni)

    def https(self, proxy, request: bytes, **kw) -> bytes:
        head, tls = self.tunnel(proxy, **kw)
        self.assertIsNotNone(tls, head)
        with tls:
            tls.sendall(request)
            return recv_all(tls)

    def lines(self):
        return [json.loads(line) for path in sorted((self.tmp / "log").glob("requests-*.jsonl"))
                for line in path.read_text().splitlines()]

    def wait_lines(self, n, timeout=5.0):
        self.assertTrue(wait_until(lambda: len(self.lines()) >= n, timeout=timeout), self.lines())
        return self.lines()

    def code_of(self, response: bytes):
        for line in response.split(b"\r\n"):
            if line.startswith(b"X-Aether-Net: "):
                return line[14:].decode()
        return None


@needs_openssl
class HttpRulesTest(ProxyCase):

    def test_a_plain_get_with_headers_rebuilt_and_cookies_dropped(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        out = self.get(proxy, "/page?x=1", extra="Cookie: s=1\r\nAuthorization: Bearer t\r\nProxy-Authorization: b\r\n"
                       "Referer: http://a.com/\r\nOrigin: http://a.com\r\nX-Secret: 42\r\nUser-Agent: curl/8\r\n"
                       "Accept: text/plain\r\nExpect: 100-continue\r\nAccept-Language: en\r\n")
        self.assertTrue(out.startswith(b"HTTP/1.1 200"), out)
        self.assertTrue(out.endswith(b"hello from the lab"))
        low = out.lower()
        self.assertNotIn(b"set-cookie", low)
        self.assertNotIn(b"alt-svc", low)
        self.assertIn(b"connection: close", low)
        hit = lab.hits[-1]
        self.assertEqual(hit["path"], "/page?x=1")
        self.assertEqual({name for name, _ in hit["headers"]},
                         {"host", "user-agent", "accept", "accept-language", "connection"})
        self.assertEqual(dict(hit["headers"])["user-agent"], "Aether/0.9 (local research agent)")
        self.assertEqual(dict(hit["headers"])["host"], HOST)
        line = self.wait_lines(1)[0]
        self.assertEqual(set(line), {"t", "cid", "method", "scheme", "host", "port", "path", "status", "bytes_in",
                                     "bytes_out", "ms", "address", "verdict"})
        self.assertEqual((line["cid"], line["method"], line["scheme"], line["host"], line["port"], line["path"],
                          line["status"], line["address"], line["verdict"]),
                         (201, "GET", "http", HOST, 80, "/page?x=1", 200, "127.0.0.1", "ok"))
        self.assertGreater(line["bytes_in"], 18)
        self.assertGreater(line["bytes_out"], 50)
        self.assertEqual(self.lookups, [HOST])

    def test_urllib_through_the_proxy(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(
            {"http": f"http://127.0.0.1:{proxy.address[1]}"}))
        with opener.open(f"http://{HOST}/", timeout=8) as reply:
            self.assertEqual(reply.read(), b"hello from the lab")

    def test_what_plain_http_refuses(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        long_path = "/" + "a" * 2100
        cases = [
            (b"GET / HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\n\r\n", "BAD_REQUEST"),
            (f"GET https://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode(), "BAD_REQUEST"),
            (f"GET http://{HOST}:8080/ HTTP/1.1\r\nHost: {HOST}:8080\r\n\r\n".encode(), "PORT"),
            (f"GET http://{HOST}:22/ HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode(), "PORT"),
            (f"GET http://user:pw@{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode(), "BAD_REQUEST"),
            (b"GET http://127.0.0.1:8080/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", "PORT"),
            (b"GET http://192.168.0.249/ HTTP/1.1\r\nHost: 192.168.0.249\r\n\r\n", "HOST_SYNTAX"),
            (b"GET http://[::ffff:127.0.0.1]/ HTTP/1.1\r\nHost: x\r\n\r\n", "HOST_SYNTAX"),
            (b"GET http://printer.lan/ HTTP/1.1\r\nHost: printer.lan\r\n\r\n", "HOST_SYNTAX"),
            (f"GET http://{HOST}/ HTTP/1.1\r\nHost: other.aether-test.net\r\n\r\n".encode(), "HOST_MISMATCH"),
            (f"GET http://{HOST}/ HTTP/1.1\r\n\r\n".encode(), "HOST_MISMATCH"),
            (f"GET http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
             .encode(), "UPGRADE"),
            (f"GET http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\nHTTP2-Settings: x\r\n\r\n".encode(), "UPGRADE"),
            (f"POST http://{HOST}/post HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 1\r\n\r\nx".encode(), "METHOD"),
            (f"PUT http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 0\r\n\r\n".encode(), "METHOD"),
            (f"DELETE http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode(), "METHOD"),
            (f"GET http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 3\r\n\r\nabc".encode(), "BODY"),
            (f"GET http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n".encode(),
             "BODY"),
            (f"GET http://{HOST}{long_path} HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode(), "URL_TOO_LONG"),
            (f"GET http://{HOST}/ HTTP/1.1\nHost: {HOST}\n\n".encode(), "BAD_REQUEST"),
            (f"GET http://{HOST}/ HTTP/1.0\r\nHost: {HOST}\r\n\r\n".encode(), "BAD_REQUEST"),
            (f"CONNECT {HOST}:80 HTTP/1.1\r\nHost: {HOST}:80\r\n\r\n".encode(), "PORT"),
            (f"CONNECT {HOST}:22 HTTP/1.1\r\n\r\n".encode(), "PORT"),
            (b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n", "HOST_SYNTAX"),
            (b"CONNECT localhost:443 HTTP/1.1\r\n\r\n", "HOST_SYNTAX"),
            (f"CONNECT {HOST} HTTP/1.1\r\n\r\n".encode(), "BAD_REQUEST"),
        ]
        for raw, code in cases:
            with self.subTest(raw=raw[:60]):
                out = self.send(proxy, raw)
                self.assertEqual(self.code_of(out), code, out)
        self.assertEqual(lab.hits, [])   # nothing reached the upstream
        self.assertEqual(self.lookups, [])   # and nothing was even looked up

    def test_no_two_way_channel_after_the_request(self):
        echo = EchoUpstream()
        proxy = self.make(http=echo)
        with socket.create_connection(proxy.address, timeout=8) as sock:
            sock.sendall(f"GET http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\n\r\nPIPELINED".encode())
            time.sleep(0.3)
            try:
                sock.sendall(b"MORE BYTES FROM THE GUEST")
            except OSError:
                pass
            out = recv_all(sock)
        self.assertIn(b"first;", out)
        self.assertNotIn(b"ECHO", out)
        self.assertEqual(bytes(echo.extra), b"")
        self.assertTrue(echo.request.startswith(b"GET / HTTP/1.1\r\nHost: " + HOST.encode()))
        self.assertNotIn(b"PIPELINED", echo.request)

    def test_upstream_interim_and_switching_answers(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        out = self.get(proxy, "/continue")
        self.assertTrue(out.startswith(b"HTTP/1.1 200"), out)
        self.assertNotIn(b"100 Continue", out)
        self.assertTrue(out.endswith(b"ok"))
        out = self.get(proxy, "/switch")
        self.assertEqual(self.code_of(out), "UPSTREAM_PROTOCOL")
        self.assertNotIn(b"101", out.split(b"\r\n")[0])

    def test_head_has_no_body(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        out = self.send(proxy, f"HEAD http://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
        self.assertTrue(out.startswith(b"HTTP/1.1 200"))
        self.assertTrue(out.endswith(b"\r\n\r\n"))


@needs_openssl
class AddressRulesTest(ProxyCase):

    def code(self, proxy, host=HOST):
        return self.code_of(self.get(proxy, host=host))

    def test_names_resolving_to_private_or_own_addresses(self):
        lab = self.lab()
        strict = self.make(http=lab, lab=False)
        self.answers = {HOST: ["127.0.0.1"], "localtest.me": ["127.0.0.1"], "rebind.aether-test.net": ["10.0.0.1"],
                        "router.aether-test.net": ["192.168.0.1"], "meta.aether-test.net": ["169.254.169.254"],
                        "v6.aether-test.net": ["2606:4700:4700::1111"]}
        for host in self.answers:
            with self.subTest(host=host):
                self.assertEqual(self.code(strict, host), "PRIVATE_ADDRESS")
        self.assertEqual(self.code(strict, "missing.aether-test.net"), "DNS_FAILED")
        self.assertEqual(lab.hits, [])

    def test_a_mixed_answer_is_refused_as_a_whole(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        self.answers = {HOST: ["127.0.0.1", "10.0.0.1"]}
        self.assertEqual(self.code(proxy), "PRIVATE_ADDRESS")
        self.assertEqual(lab.hits, [])

    def test_own_and_denied_addresses(self):
        lab = self.lab()
        own = self.make(http=lab, own=frozenset({"127.0.0.1"}))
        self.assertEqual(self.code(own), "HOST_ADDRESS")
        own.stop()
        denied = self.make(http=lab, deny_addresses=["127.0.0.0/8"])
        self.assertEqual(self.code(denied), "DENIED_ADDRESS")
        self.assertEqual(lab.hits, [])

    def test_pinning_one_lookup_per_request(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        self.answers = {HOST: [["127.0.0.1"], ["10.0.0.1"]]}   # a rebinding resolver
        out = self.get(proxy)
        self.assertTrue(out.startswith(b"HTTP/1.1 200"), out)
        self.assertEqual(self.lookups, [HOST])
        self.assertEqual(len(lab.hits), 1)
        self.assertEqual(self.wait_lines(1)[0]["address"], "127.0.0.1")
        self.assertEqual(self.code(proxy), "PRIVATE_ADDRESS")   # the second request sees the second answer
        self.assertEqual(len(lab.hits), 1)


@needs_openssl
class TunnelTest(ProxyCase):

    def request(self, path="/", host=HOST, extra=""):
        return f"GET {path} HTTP/1.1\r\nHost: {host}\r\n{extra}\r\n".encode()

    def test_https_through_connect(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab)
        out = self.https(proxy, self.request("/a", extra="Cookie: x=1\r\n"))
        self.assertTrue(out.startswith(b"HTTP/1.1 200"), out)
        self.assertTrue(out.endswith(b"hello from the lab"))
        self.assertNotIn(b"set-cookie", out.lower())
        self.assertEqual({n for n, _ in lab.hits[-1]["headers"]}, {"host", "user-agent", "connection"})
        line = self.wait_lines(1)[0]
        self.assertEqual((line["method"], line["scheme"], line["port"], line["path"], line["verdict"]),
                         ("GET", "https", 443, "/a", "ok"))

    def test_urllib_https_through_the_proxy(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": f"http://127.0.0.1:{proxy.address[1]}"}),
            urllib.request.HTTPSHandler(context=self.guest_context()))
        with opener.open(f"https://{HOST}/", timeout=8) as reply:
            self.assertEqual(reply.read(), b"hello from the lab")

    def test_sni_must_equal_the_connect_host(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab)
        loose = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        loose.check_hostname = False
        loose.verify_mode = ssl.CERT_NONE
        for sni in ("other.aether-test.net", None):
            with self.subTest(sni=sni):
                with self.assertRaises(OSError):
                    head, tls = self.tunnel(proxy, sni=sni, context=loose)
                    tls.sendall(self.request())
                    if not recv_all(tls):
                        raise OSError("closed")
        verdicts = [line["verdict"] for line in self.wait_lines(2)]
        self.assertEqual(verdicts, ["SNI_MISMATCH", "SNI_MISMATCH"])
        self.assertEqual(lab.hits, [])

    def test_inside_the_tunnel(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab)
        cases = [
            (self.request(host="other.aether-test.net"), "HOST_MISMATCH"),
            (f"GET https://{HOST}/ HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode(), "BAD_REQUEST"),
            (f"CONNECT {HOST}:443 HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode(), "BAD_REQUEST"),
            (b"SSH-2.0-OpenSSH_9.6\r\n\r\n", "BAD_REQUEST"),
            (self.request(extra="Upgrade: websocket\r\nConnection: upgrade\r\n"), "UPGRADE"),
            (f"POST /post HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 2\r\n\r\nhi".encode(), "METHOD"),
        ]
        for raw, code in cases:
            with self.subTest(raw=raw[:40]):
                self.assertEqual(self.code_of(self.https(proxy, raw)), code)
        self.assertEqual(lab.hits, [])

    def test_not_tls_after_connect_closes(self):
        proxy = self.make()
        with socket.create_connection(proxy.address, timeout=8) as sock:
            sock.sendall(f"CONNECT {HOST}:443 HTTP/1.1\r\nHost: {HOST}:443\r\n\r\n".encode())
            self.assertTrue(sock.recv(100).startswith(b"HTTP/1.1 200"))
            sock.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")
            self.assertEqual(recv_all(sock), b"")
        self.assertEqual(self.wait_lines(1)[0]["verdict"], "CLIENT_TLS")

    def test_bytes_before_the_tunnel_opens(self):
        proxy = self.make()
        out = self.send(proxy, f"CONNECT {HOST}:443 HTTP/1.1\r\n\r\n\x16\x03\x01".encode())
        self.assertEqual(self.code_of(out), "BAD_REQUEST")

    def test_h2_is_never_negotiated(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab)
        head, tls = self.tunnel(proxy, context=self.guest_context(alpn=("h2",)))
        with tls:
            self.assertIsNone(tls.selected_alpn_protocol())
            tls.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
            self.assertEqual(self.code_of(recv_all(tls)), "BAD_REQUEST")
        head, tls = self.tunnel(proxy, context=self.guest_context(alpn=("h2", "http/1.1")))
        with tls:
            self.assertEqual(tls.selected_alpn_protocol(), "http/1.1")

    def test_an_upstream_certificate_that_does_not_verify(self):
        lab = self.lab(tls=True)
        system = ssl.create_default_context()   # the system store does not know the lab CA
        proxy = self.make(tls=lab, upstream_context=system)
        out = self.https(proxy, self.request())
        self.assertTrue(out.startswith(b"HTTP/1.1 502"), out)
        self.assertEqual(self.code_of(out), "UPSTREAM_TLS")

    def test_the_post_allowlist(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab, post_allow=[{"host": HOST, "path": "/post", "max_body": 100}])
        out = self.https(proxy, f"POST /post?q=1 HTTP/1.1\r\nHost: {HOST}\r\nContent-Type: text/plain\r\n"
                                f"Content-Length: 3\r\nCookie: a\r\n\r\nabc".encode())
        self.assertTrue(out.endswith(b"got 3"), out)
        hit = lab.hits[-1]
        self.assertEqual((hit["command"], hit["path"], hit["body"]), ("POST", "/post?q=1", b"abc"))
        self.assertEqual({n for n, _ in hit["headers"]},
                         {"host", "user-agent", "content-type", "content-length", "connection"})
        cases = [(f"POST /other HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 1\r\n\r\nx", "METHOD"),
                 (f"POST /post HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 200\r\n\r\n" + "x" * 200, "BODY"),
                 (f"POST /post HTTP/1.1\r\nHost: {HOST}\r\n\r\n", "BODY"),
                 (f"POST /post HTTP/1.1\r\nHost: {HOST}\r\nTransfer-Encoding: chunked\r\n\r\n1\r\nx\r\n0\r\n\r\n",
                  "BODY")]
        for raw, code in cases:
            with self.subTest(raw=raw[:30]):
                self.assertEqual(self.code_of(self.https(proxy, raw.encode())), code)
        self.assertEqual(len(lab.hits), 1)
        # 12-14 (review): matched by segments, and nothing an origin server could normalise elsewhere
        for path in ("/postadmin", "/post/../x", "/post/./x", "/post/%2e%2e/x", "/post/%2E%2E/x", "/post%2F..%2Fx",
                     "/post%2fx", "/post\\..\\x", "/post/%5c", "/x/../post"):
            with self.subTest(path=path):
                raw = f"POST {path} HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 1\r\n\r\nx"
                self.assertEqual(self.code_of(self.https(proxy, raw.encode())), "METHOD")
        self.assertEqual(len(lab.hits), 1)
        out = self.https(proxy, f"POST /post/sub HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 1\r\n\r\nx".encode())
        self.assertTrue(out.endswith(b"got 1"), out)

    def test_post_paths_by_segment(self):
        self.assertTrue(np._under("/post", "/post"))
        self.assertTrue(np._under("/post/a/b", "/post"))
        self.assertTrue(np._under("/post/a", "/post/"))
        self.assertTrue(np._under("/anything", "/"))
        self.assertFalse(np._under("/postadmin", "/post"))
        self.assertFalse(np._under("/pos", "/post"))
        for odd in ("/a/../b", "/a/./b", "/a/..", "/a%2e%2e", "/a%2F", "/a\\b", "/a%5Cb"):
            self.assertTrue(np._odd_post_path(odd), odd)
        for fine in ("/search", "/a.b/c..d/", "/v1.2/x", "/%41"):
            self.assertFalse(np._odd_post_path(fine), fine)


@needs_openssl
class LimitsTest(ProxyCase):

    def test_the_size_cut_mid_stream(self):
        lab = self.lab()
        proxy = self.make(http=lab, max_response_bytes=1000)
        out = self.get(proxy, "/big")
        self.assertTrue(out.startswith(b"HTTP/1.1 200"))
        self.assertLess(len(out), 1000)
        line = self.wait_lines(1)[0]
        self.assertEqual(line["verdict"], "CUT_SIZE")
        self.assertLessEqual(line["bytes_in"], 1000)

    def test_daily_request_budget(self):
        lab = self.lab()
        proxy = self.make(http=lab, requests_per_day=1)
        self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))
        out = self.get(proxy)
        self.assertTrue(out.startswith(b"HTTP/1.1 503"))
        self.assertEqual(self.code_of(out), "BUDGET")

    def test_daily_download_budget_cuts_mid_stream(self):
        lab = self.lab()
        proxy = self.make(http=lab, daily_bytes_in=1000)
        self.get(proxy, "/big")
        self.assertEqual(self.wait_lines(1)[0]["verdict"], "BUDGET")
        self.assertEqual(self.code_of(self.get(proxy)), "BUDGET")

    def test_the_per_host_bucket(self):
        lab = self.lab()
        proxy = self.make(http=lab, host_burst=2, host_rate=1.0)
        codes = [self.code_of(self.get(proxy)) for _ in range(3)]
        self.assertEqual(codes, [None, None, "RATE"])
        self.now[0] += 1.0
        self.assertIsNone(self.code_of(self.get(proxy)))

    def test_concurrency_caps(self):
        for over in ({"connections_per_vm": 1}, {"connections_total": 1}):
            with self.subTest(over=over):
                proxy = self.make(**over)
                hold = socket.create_connection(proxy.address, timeout=8)
                try:
                    self.assertTrue(wait_until(lambda: proxy.per_cid.get(self.cid) == 1))
                    out = self.get(proxy)
                    self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
                    self.assertEqual(self.code_of(out), "BUSY")
                finally:
                    hold.close()
                proxy.stop()

    def test_timeouts(self):
        lab = self.lab()
        proxy = self.make(http=lab, head_timeout=0.3, idle_timeout=0.5, request_timeout=1.0)
        with socket.create_connection(proxy.address, timeout=8) as sock:
            sock.sendall(b"GET http://lab")
            out = recv_all(sock)
        self.assertEqual(self.code_of(out), "TIMEOUT")
        self.assertEqual(self.code_of(self.get(proxy, "/hang")), "TIMEOUT")   # the upstream went quiet
        started = time.monotonic()
        self.get(proxy, "/slow")   # streams for 15 s; the request limit is 1 s
        self.assertLess(time.monotonic() - started, 4)
        verdicts = [line["verdict"] for line in self.wait_lines(3)]
        self.assertEqual(verdicts.count("TIMEOUT"), 3, verdicts)


@needs_openssl
class SwitchesTest(ProxyCase):

    def test_each_flag_turns_it_off(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))
        flag = self.tmp / "netflag" / "OFF"
        root_flag = self.tmp / "etc" / "OFF"
        for make, undo, by in ((lambda: flag.touch(), lambda: flag.unlink(), "flag"),
                               (lambda: root_flag.touch(), lambda: root_flag.unlink(), "root_flag"),
                               (lambda: (self.tmp / "netflag").rmdir(), lambda: (self.tmp / "netflag").mkdir(),
                                "flag_dir_missing")):
            with self.subTest(by=by):
                make()
                out = self.get(proxy)
                self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
                self.assertEqual(self.code_of(out), "OFF")
                self.assertEqual(proxy.gate(), ("OFF", by))
                undo()
                self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))
        self.assertEqual(len(lab.hits), 4)

    def test_a_cut_file_that_cannot_be_read_counts_as_a_cut(self):
        proxy = self.make()
        (self.tmp / "state" / "cut.json").write_text("{not json")
        self.assertEqual(proxy.gate(), ("CUT", "CUT_UNREADABLE"))
        self.assertEqual(self.code_of(self.get(proxy)), "CUT")

    def test_an_open_download_closes_within_a_second(self):
        lab = self.lab()
        proxy = self.make(http=lab, tick=1.0)
        with socket.create_connection(proxy.address, timeout=8) as sock:
            sock.sendall(f"GET http://{HOST}/slow HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
            self.assertTrue(sock.recv(12).startswith(b"HTTP/1.1 200"))
            (self.tmp / "netflag" / "OFF").touch()
            started = time.monotonic()
            recv_all(sock)
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertEqual(self.wait_lines(1)[0]["verdict"], "OFF")

    def test_refused_cids_and_their_rate_limited_log(self):
        proxy = self.make()
        self.cid = 100   # the workshop's range
        for _ in range(3):
            with socket.create_connection(proxy.address, timeout=8) as sock:
                self.assertEqual(recv_all(sock), b"")
        self.assertTrue(wait_until(lambda: proxy.state["blocked"] == 3, timeout=3))
        lines = self.wait_lines(1)
        self.assertEqual((lines[0]["verdict"], lines[0]["cid"], lines[0]["count"]), ("REFUSED_CID", 100, 1))
        self.now[0] += 61
        with socket.create_connection(proxy.address, timeout=8) as sock:
            recv_all(sock)
        lines = self.wait_lines(2)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1]["count"], 3)   # two suppressed, plus this one
        self.assertFalse(proxy.cid_allowed(199))
        self.assertFalse(proxy.cid_allowed(216))
        self.assertTrue(proxy.cid_allowed(200) and proxy.cid_allowed(215))
        self.assertFalse(proxy.cid_allowed(None))


class AnomalyTest(ProxyCase):
    """The accounting itself, without sockets (the clock is the test's)."""

    def test_request_spike(self):
        proxy = self.make(start=False, spike_requests_10s=3)
        for _ in range(3):
            proxy.note_arrival()
        with self.assertRaises(np.Refuse):
            proxy.note_arrival()
        self.assertEqual(proxy.gate(), ("CUT", "REQUEST_SPIKE"))

    def test_distinct_hosts(self):
        proxy = self.make(start=False, hosts_per_hour=2)
        proxy.admit("a1.example.com")
        proxy.admit("a2.example.com")
        proxy.admit("a1.example.com")
        with self.assertRaises(np.Refuse):
            proxy.admit("a3.example.com")
        self.assertEqual(proxy.gate(), ("CUT", "HOSTS_HOUR"))
        for name in ("cut.json", "state.json"):
            (self.tmp / "state" / name).unlink()
        proxy = self.make(start=False, hosts_per_day=2)
        for i in range(2):
            proxy.admit(f"b{i}.example.com")
            self.now[0] += 2 * 3600
        with self.assertRaises(np.Refuse):
            proxy.admit("b9.example.com")
        self.assertEqual(proxy.gate(), ("CUT", "HOSTS_DAY"))

    def test_blocked_requests_count_only_policy_blocks(self):
        proxy = self.make(start=False, blocked_per_10min=3)
        for code in ("DNS_FAILED", "UPSTREAM_TLS", "CUT_SIZE", "RATE", "BUDGET", "TIMEOUT") * 3:
            proxy.note_blocked(code)
        self.assertIsNone(proxy.gate())
        for code in ("PRIVATE_ADDRESS", "PORT", "REFUSED_CID"):
            proxy.note_blocked(code)
        self.assertIsNone(proxy.gate())
        self.now[0] += 601   # the window is 10 minutes
        for code in ("METHOD", "BODY", "SNI_MISMATCH"):
            proxy.note_blocked(code)
        self.assertIsNone(proxy.gate())
        proxy.note_blocked("HOST_SYNTAX")
        self.assertEqual(proxy.gate(), ("CUT", "BLOCKED"))

    def test_byte_spike(self):
        proxy = self.make(start=False, spike_bytes_10min=1000)
        proxy.add_bytes_in(600)
        self.assertIsNone(proxy.gate())
        proxy.add_bytes_in(600)
        self.assertEqual(proxy.gate(), ("CUT", "BYTE_SPIKE"))

    def test_log_cap(self):
        proxy = self.make(start=False, log_cap_bytes=500)
        for _ in range(10):
            proxy.log({"cid": 201, "verdict": "ok", "path": "/" + "p" * 60})
        self.assertEqual(proxy.gate(), ("CUT", "LOG_CAP"))
        size = sum(p.stat().st_size for p in (self.tmp / "log").glob("requests-*"))
        self.assertLessEqual(size, 500)
        self.assertGreater(size, 0)   # the line that reached the cap is written, and those that still fit
        # 12-14 (review): the first cut lifts after 6 h, but a full day stays shut until local midnight
        self.now[0] += 6 * 3600 + 1
        self.assertEqual(proxy.gate(), ("CUT", "LOG_CAP"))
        self.assertFalse((self.tmp / "state" / "cut.json").exists())
        status = proxy.status()
        self.assertEqual((status["state"], status["cut"]["reason"], status["cut"]["sticky"]), ("cut", "LOG_CAP", False))
        self.assertGreater(status["cut"]["until"], self.now[0])
        self.assertEqual(proxy._day(status["cut"]["until"]), proxy._day(self.now[0] + 86400))
        again = self.make(start=False, log_cap_bytes=500)   # a restart does not reopen a full day
        self.assertEqual(again.gate(), ("CUT", "LOG_CAP"))
        self.now[0] += 12 * 3600   # the next day
        self.assertIsNone(again.gate())

    def test_the_cap_keeps_room_for_open_connections(self):
        proxy = self.make(start=False, connections_total=1, url_max=100)
        self.assertEqual(proxy.log_reserve, 2 * (2 * 100 + 4096))
        proxy.config["log_cap_bytes"] = proxy.log_reserve + 300
        proxy.log({"cid": 201, "verdict": "ok", "path": "/a"})
        self.assertIsNone(proxy.gate())
        proxy.log({"cid": 201, "verdict": "ok", "path": "/" + "b" * 250})   # past cap - reserve: cut, but written
        self.assertEqual(proxy.gate(), ("CUT", "LOG_CAP"))
        proxy.log({"cid": 201, "verdict": "CUT", "path": "/c"})   # a connection that was open still gets its line
        self.assertEqual([l["path"][:2] for l in self.lines()], ["/a", "/b", "/c"])

    def test_a_log_that_cannot_be_written_turns_it_off(self):
        lab = self.lab()
        proxy = self.make(http=lab)
        real, errors = np._append, []

        def full(path, data):
            if path.name.startswith("requests-"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(path, data)
        hook = threading.excepthook
        threading.excepthook = lambda args: errors.append(args.exc_value)
        self.addCleanup(setattr, threading, "excepthook", hook)
        with mock.patch.object(np, "_append", side_effect=full), mock.patch.object(np.sys, "stderr", io.StringIO()):
            first = self.get(proxy)
            self.assertTrue(first.startswith(b"HTTP/1.1 200"), first)   # the one request that found it out
            self.assertTrue(wait_until(lambda: proxy.gate() is not None))
            self.assertEqual(proxy.gate(), ("OFF", "log_unwritable"))
            self.assertEqual(self.code_of(self.get(proxy)), "OFF")
        self.assertEqual(len(lab.hits), 1)
        self.assertEqual(errors, [])   # nothing escaped _serve
        self.assertEqual(proxy.gate(), ("OFF", "log_unwritable"))   # until a restart
        events = [json.loads(l)["event"] for l in (self.tmp / "log" / "events.jsonl").read_text().splitlines()]
        self.assertIn("log_unwritable", events)

    def test_a_restart_loop(self):
        proxy = self.make(start=False, restarts_per_hour=2)
        proxy.record_start()
        proxy.record_start()
        self.assertIsNone(proxy.gate())
        proxy.record_start()
        self.assertEqual(proxy.gate(), ("CUT", "RESTARTS"))

    def test_first_cut_lifts_after_six_hours_a_second_one_stays(self):
        proxy = self.make(start=False)
        proxy.cut("BLOCKED")
        cut = json.loads((self.tmp / "state" / "cut.json").read_text())
        self.assertEqual((cut["sticky"], cut["until"] - cut["at"]), (False, 6 * 3600))
        self.now[0] += 6 * 3600 - 1
        self.assertEqual(proxy.gate(), ("CUT", "BLOCKED"))
        self.now[0] += 2
        self.assertIsNone(proxy.gate())
        self.assertFalse((self.tmp / "state" / "cut.json").exists())
        proxy.cut("HOSTS_HOUR")   # within 24 h of the first: sticky
        cut = json.loads((self.tmp / "state" / "cut.json").read_text())
        self.assertEqual((cut["sticky"], cut["until"]), (True, None))
        self.now[0] += 30 * 3600
        self.assertEqual(proxy.gate(), ("CUT", "HOSTS_HOUR"))
        (self.tmp / "state" / "cut.json").unlink()   # the user's sudo rm
        self.now[0] += 25 * 3600
        proxy.cut("BLOCKED")
        self.assertFalse(json.loads((self.tmp / "state" / "cut.json").read_text())["sticky"])
        events = [json.loads(l)["event"] for l in (self.tmp / "log" / "events.jsonl").read_text().splitlines()]
        self.assertEqual(events, ["cut", "lift", "cut", "cut"])

    def test_budgets_and_rates(self):
        proxy = self.make(start=False, requests_per_day=3, requests_per_minute=2, host_per_day=10)
        proxy.admit("a.example.com")
        proxy.admit("b.example.com")
        with self.assertRaises(np.Refuse) as caught:
            proxy.admit("c.example.com")
        self.assertEqual(caught.exception.code, "RATE")
        self.now[0] += 61
        proxy.admit("c.example.com")
        with self.assertRaises(np.Refuse) as caught:
            proxy.admit("d.example.com")
        self.assertEqual(caught.exception.code, "BUDGET")
        self.now[0] += 86400   # a new day
        proxy.admit("d.example.com")
        proxy = self.make(start=False, host_per_day=1, daily_bytes_out=100, daily_bytes_in=100)
        self.now[0] += 86400
        proxy.admit("e.example.com")
        with self.assertRaises(np.Refuse) as caught:
            proxy.admit("e.example.com")
        self.assertEqual(caught.exception.code, "RATE")
        proxy.add_bytes_out(60)
        with self.assertRaises(np.Refuse) as caught:
            proxy.add_bytes_out(60)
        self.assertEqual(caught.exception.code, "BUDGET")
        self.assertTrue(proxy.add_bytes_in(101))
        with self.assertRaises(np.Refuse) as caught:
            proxy.admit("f.example.com")
        self.assertEqual(caught.exception.code, "BUDGET")

    def test_state_survives_a_restart(self):
        first = self.make(start=False)
        for host in ("a.example.com", "b.example.com", "a.example.com"):
            first.admit(host)
        first.add_bytes_in(100)
        first.cut("BLOCKED")
        first.flush()
        second = self.make(start=False)
        self.assertEqual((second.state["requests"], second.state["bytes_in"], len(second.state["hosts"])), (3, 100, 2))
        (self.tmp / "state" / "cut.json").unlink()
        second.cut("BLOCKED")
        self.assertTrue(json.loads((self.tmp / "state" / "cut.json").read_text())["sticky"])
        self.assertEqual(os.stat(self.tmp / "state" / "state.json").st_mode & 0o777, 0o600)

    def test_an_unreadable_state_keeps_it_down(self):
        (self.tmp / "state" / "state.json").write_text("garbage")
        with self.assertRaises(np.SetupError):
            self.make(start=False)
        (self.tmp / "state" / "state.json").write_text('{"requests": "many"}')
        with self.assertRaises(np.SetupError):
            self.make(start=False)

    def test_status_file(self):
        proxy = self.make(start=False)
        proxy.admit("a.example.com")
        proxy.note_blocked("PORT")
        proxy.flush()
        status = json.loads((self.tmp / "state" / "status.json").read_text())
        self.assertEqual((status["version"], status["state"], status["off_by"], status["cut"], status["connections"]),
                         (1, "on", None, None, 0))
        self.assertEqual(status["deny"], [])
        denied = self.make(start=False, deny_addresses=["203.0.113.7"])
        self.assertEqual(denied.status()["deny"], ["203.0.113.7/32"])
        self.assertEqual({k: status["today"][k] for k in ("requests", "hosts", "blocked")},
                         {"requests": 1, "hosts": 1, "blocked": 1})
        self.assertEqual(os.stat(self.tmp / "state" / "status.json").st_mode & 0o777, 0o644)
        if OPENSSL:
            self.assertRegex(status["ca_sha256"] or "", r"^[0-9a-f]{64}$")
        (self.tmp / "netflag" / "OFF").touch()
        proxy.flush()
        status = json.loads((self.tmp / "state" / "status.json").read_text())
        self.assertEqual((status["state"], status["off_by"]), ("off", "flag"))
        (self.tmp / "netflag" / "OFF").unlink()
        proxy.cut("BLOCKED")
        proxy.flush()
        status = json.loads((self.tmp / "state" / "status.json").read_text())
        self.assertEqual((status["state"], status["cut"]["reason"], status["cut"]["sticky"]), ("cut", "BLOCKED", False))


# ----------------------------------------------------------------------
# Certificates
# ----------------------------------------------------------------------

def handshake(cert, key, cafile, name) -> bool:
    """True if a client trusting cafile accepts this server certificate for name."""
    a, b = socket.socketpair()
    a.settimeout(5)
    b.settimeout(5)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(str(cert), str(key))
    client = ssl.create_default_context(cafile=str(cafile))
    client.verify_flags |= ssl.VERIFY_X509_STRICT   # the guest's Python 3.13 verifies strictly

    def serve():
        try:
            with server.wrap_socket(a, server_side=True):
                pass
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with client.wrap_socket(b, server_hostname=name):
            return True
    except ssl.SSLCertVerificationError:
        return False
    finally:
        a.close()
        b.close()
        thread.join(5)


@needs_openssl
class CertificateTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netproxy-certs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_minting_with_each_openssl(self):
        for i, binary in enumerate(OPENSSLS):   # 12-14: a folder each (both live in a "bin")
            with self.subTest(openssl=binary):
                store = np.CertStore(self.tmp / f"openssl{i}", binary)
                sha = store.init_ca(hostnames=("g16",))
                self.assertRegex(sha, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")
                self.assertEqual(store.init_ca(), sha)   # idempotent: the CA is kept
                self.assertEqual(os.stat(store.private).st_mode & 0o777, 0o700)
                self.assertEqual(os.stat(store.ca_key).st_mode & 0o777, 0o600)
                self.assertEqual(os.stat(store.leaf_key).st_mode & 0o777, 0o600)
                self.assertEqual(os.stat(store.ca_crt).st_mode & 0o777, 0o644)
                text = subprocess.run([binary, "x509", "-in", str(store.ca_crt), "-noout", "-text"],
                                      capture_output=True, text=True, check=True).stdout
                self.assertIn("pathlen:0", text)
                self.assertIn("Name Constraints", text)
                self.assertIn("192.168.0.0/255.255.0.0", text)
                self.assertIn("DNS:lan", text)
                self.assertIn("DNS:g16", text)
                store.context(HOST)
                self.assertTrue(handshake(store.path(HOST), store.leaf_key, store.ca_crt, HOST))
                self.assertFalse(handshake(store.path(HOST), store.leaf_key, store.ca_crt, "other.aether-test.net"))
                # even a certificate the proxy would never mint is refused by the name constraints
                store.mint("printer.lan", store.path("printer.lan"))
                self.assertFalse(handshake(store.path("printer.lan"), store.leaf_key, store.ca_crt, "printer.lan"))
                with self.assertRaises(np.Refuse):
                    store.mint("a.com -x", store.path("x"))

    def test_a_host_longer_than_a_cn(self):
        # 12-14 (review): openssl refuses a CN over 64 characters; the SAN carries the name
        host = "a" * 60 + ".s3.us-west-2.amazonaws.com"
        self.assertGreater(len(host), 64)
        np.check_host(host)
        for i, binary in enumerate(OPENSSLS):
            with self.subTest(openssl=binary):
                store = np.CertStore(self.tmp / f"long{i}", binary)
                store.init_ca()
                store.context(host)
                text = subprocess.run([binary, "x509", "-in", str(store.path(host)), "-noout", "-text"],
                                      capture_output=True, text=True, check=True).stdout
                self.assertIn(f"DNS:{host}", text)
                self.assertIn(np.LONG_HOST_CN, text)
                self.assertTrue(handshake(store.path(host), store.leaf_key, store.ca_crt, host))
                short = "b" * 50 + ".example.org"   # up to 64 the CN is still the host
                store.context(short)
                self.assertIn(f"CN={short}", subprocess.run(
                    [binary, "x509", "-in", str(store.path(short)), "-noout", "-subject"],
                    capture_output=True, text=True, check=True).stdout.replace(" = ", "="))

    def test_certificates_start_an_hour_back_where_openssl_can(self):
        # 12-14 (live test): the fresh guest's clock was 1.4 s behind the G16's: "certificate is not yet valid"
        import ssl as ssl_module
        for i, binary in enumerate(OPENSSLS):
            with self.subTest(openssl=binary):
                store = np.CertStore(self.tmp / f"openssl{i}", binary)
                store.init_ca()
                store.context(HOST)
                can = np.validity_args(binary, 30)[0] == "-not_before"
                for path in (store.ca_crt, store.path(HOST)):
                    dates = subprocess.run([binary, "x509", "-in", str(path), "-noout", "-startdate", "-enddate"],
                                           capture_output=True, text=True, check=True).stdout
                    start = ssl_module.cert_time_to_seconds(dates.split("notBefore=")[1].split("\n")[0].strip())
                    end = ssl_module.cert_time_to_seconds(dates.split("notAfter=")[1].split("\n")[0].strip())
                    if can:
                        self.assertLess(start, time.time() - np.BACKDATE + 120)
                    else:
                        self.assertGreater(start, time.time() - 120)
                    self.assertGreater(end, time.time() + 29 * 86400)
                self.assertTrue(handshake(store.path(HOST), store.leaf_key, store.ca_crt, HOST))
        self.assertEqual(np.validity_args("/nonexistent/openssl", 30), ["-days", "30"])

    def test_the_cache(self):
        store = np.CertStore(self.tmp, OPENSSL, cache_max=3, mint_rate=100.0)
        store.init_ca()
        store.context(HOST)
        path = store.path(HOST)
        minted = path.stat().st_mtime
        store.context(HOST)
        np.CertStore(self.tmp, OPENSSL).context(HOST)   # a fresh store reuses the file too
        self.assertEqual(path.stat().st_mtime, minted)
        old = time.time() - 24 * 86400   # fewer than 7 of its 30 days left
        os.utime(path, (old, old))
        np.CertStore(self.tmp, OPENSSL).context(HOST)
        self.assertGreater(path.stat().st_mtime, old + 86400)
        for i in range(5):
            store.context(f"h{i}.aether-test.net")
        self.assertEqual(len(list(store.certs.glob("*.pem"))), 3)

    def test_the_mint_rate(self):
        store = np.CertStore(self.tmp, OPENSSL, mint_rate=0.5)
        store.init_ca()
        store.context("m1.aether-test.net")
        with self.assertRaises(np.Refuse) as caught:
            store.context("m2.aether-test.net")
        self.assertEqual(caught.exception.code, "RATE")

    def test_a_new_ca_drops_the_old_certificates(self):
        store = np.CertStore(self.tmp, OPENSSL, mint_rate=100.0)
        first = store.init_ca()
        store.context(HOST)
        self.assertNotEqual(store.init_ca(new=True), first)
        self.assertEqual(list(store.certs.glob("*.pem")), [])


# ----------------------------------------------------------------------
# The command line and the G16 files
# ----------------------------------------------------------------------

def run_cli(*args, timeout=30):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, timeout=timeout)


class CommandLineTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netproxy-cli-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for name in ("state", "log", "netflag"):
            (self.tmp / name).mkdir()

    def write_config(self, **over):
        config = {"listen_port": 13128, "allowed_cids": [[77, 77]], "state_dir": str(self.tmp / "state"),
                  "log_dir": str(self.tmp / "log"), "flag_dir": str(self.tmp / "netflag"),
                  "root_flag": str(self.tmp / "OFF"), "openssl": OPENSSL or "/usr/bin/openssl"}
        config.update(over)
        path = self.tmp / "netproxy.json"
        path.write_text(json.dumps(config))
        return path

    def test_check_config(self):
        self.assertEqual(run_cli("check-config", "--config", str(G16 / "netproxy.json")).returncode, 0)
        bad = self.write_config(listen_port="x")
        self.assertEqual(run_cli("check-config", "--config", str(bad)).returncode, 2)

    def test_refusals(self):
        config = self.write_config()
        cases = [("serve", "--config", str(config)),                       # writable config: not installed right
                 ("serve", "--test", "--config", str(config)),             # no --max-seconds
                 ("serve", "--config", str(config), "--listen", "tcp:127.0.0.1:0", "--test-cid", "77"),
                 ("serve", "--test", "--config", str(self.write_config(listen_port=3128)), "--max-seconds", "5"),
                 ("serve", "--test", "--config", str(self.write_config(allowed_cids=[[200, 215]])),
                  "--max-seconds", "5")]
        for args in cases:
            with self.subTest(args=args):
                done = run_cli(*args)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn("aether-netproxy:", done.stderr)

    def test_the_service_needs_the_wan_address_denied(self):
        # 12-14 (review): fail closed; --test and check-config still take [] (tests, the pre-root live test)
        args = SimpleNamespace(test=False, listen=None, test_cid=None, max_seconds=None)
        with mock.patch.object(np, "check_install"), mock.patch.object(np, "Proxy") as proxy:
            with self.assertRaises(np.SetupError) as caught:
                np._serve_main(args, self.write_config())
            self.assertIn("deny_addresses is empty", str(caught.exception))
            proxy.assert_not_called()
        with self.assertRaises(np.SetupError):
            np.check_service_config(np.make_config({"deny_addresses": []}))
        np.check_service_config(np.make_config({"deny_addresses": ["203.0.113.7/32"]}))
        self.assertEqual(run_cli("check-config", "--config", str(self.write_config())).returncode, 0)

    @needs_openssl
    def test_init_ca_and_a_test_serve(self):
        config = self.write_config()
        first = run_cli("init-ca", "--config", str(config))
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("SHA-256 fingerprint", first.stdout)
        self.assertEqual(run_cli("init-ca", "--config", str(config)).stdout, first.stdout)
        proc = subprocess.Popen([sys.executable, "-I", str(SCRIPT), "serve", "--test", "--config", str(config),
                                 "--listen", "tcp:127.0.0.1:0", "--test-cid", "77", "--max-seconds", "20"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            line = proc.stdout.readline()
            self.assertIn("listening on tcp:127.0.0.1:", line, proc.stderr.read() if not line else "")
            port = int(line.split("tcp:127.0.0.1:")[1].split()[0])
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n")
                self.assertIn(b"X-Aether-Net: BAD_REQUEST", recv_all(sock))
            proc.terminate()
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.stderr.close()
        status = json.loads((self.tmp / "state" / "status.json").read_text())
        self.assertEqual(status["state"], "stopped")


class G16FilesTest(unittest.TestCase):

    def test_the_service(self):
        unit = (G16 / "aether-net.service").read_text()
        for line in ("User=aethernet", "ExecStart=/usr/bin/python3 -I /srv/aether-net/aether-netproxy serve "
                     "--config /srv/aether-net/netproxy.json", "Restart=on-failure", "StartLimitBurst=5",
                     "NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectSystem=strict", "ProtectHome=yes",
                     "PrivateDevices=yes", "ReadWritePaths=/var/lib/aether-net /var/log/aether-net",
                     "IPAddressAllow=127.0.0.53/32 127.0.0.54/32", "AllowedCPUs=12-19", "MemoryMax=512M",
                     "TasksMax=64", "RestrictAddressFamilies=AF_UNIX AF_INET AF_VSOCK AF_NETLINK"):
            self.assertIn(line + "\n", unit)
        deny = next(l for l in unit.splitlines() if l.startswith("IPAddressDeny=")).split("=", 1)[1].split()
        for net in ("localhost", "link-local", "multicast", "10.0.0.0/8", "100.64.0.0/10", "172.16.0.0/12",
                    "192.168.0.0/16", "0.0.0.0/8", "198.18.0.0/15", "240.0.0.0/4", "::/0"):
            self.assertIn(net, deny)
        inaccessible = next(l for l in unit.splitlines() if l.startswith("InaccessiblePaths="))
        for path in ("-/srv/aether ", "-/srv/aether-vm/run", "-/srv/aether-vm/work", "-/srv/aether-vm/images"):
            self.assertIn(path, inaccessible + " ")
        self.assertNotIn("AF_INET6", unit)

    def test_the_firewall_table(self):
        nft = (G16 / "fw.nft").read_text()
        self.assertIn("table inet aether_net {", nft)
        self.assertIn('meta skuid "aethervm" ct state established,related accept', nft)
        self.assertIn('meta skuid "aethervm" counter drop', nft)
        self.assertNotIn("ufw", nft.split("table inet aether_net\n")[1])
        unit = (G16 / "aether-net-fw.service").read_text()
        self.assertIn("ExecStart=/usr/sbin/nft -f /etc/aether-net/fw.nft\n", unit)
        self.assertIn("ExecStop=-/usr/sbin/nft delete table inet aether_net\n", unit)

    def test_the_setup_script(self):
        path = G16 / "net-setup.sh"
        script = path.read_text()
        self.assertIn("set -euo pipefail", script)
        self.assertEqual(subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode, 0)
        low = script.lower()
        for never in ("update-ca-certificates", "ca-certificates", "/usr/local/share/ca", "/etc/ssl", "trust anchor",
                      "certutil", "add-trusted", "ufw ", "curl ", "wget ", "apt", "pip "):
            self.assertNotIn(never, low, never)
        for line in (
                "useradd --system --user-group --no-create-home --home-dir /var/lib/aether-net --shell "
                "/usr/sbin/nologin aethernet",
                "usermod -p '*' aethernet",
                "for group in sudo adm lxd kvm aethervm; do",
                "install -d -o root -g root -m 0755 /srv/aether-net",
                'install -o root -g root -m 0755 "$PROXY" /srv/aether-net/aether-netproxy',
                'install -o root -g root -m 0644 "$CONFIG" /srv/aether-net/netproxy.json',
                "install -d -o aethernet -g aethernet -m 0755 /var/lib/aether-net",
                "install -d -o aethernet -g aethernet -m 0755 /var/log/aether-net",
                "install -d -o root -g root -m 0755 /etc/aether-net",
                "install -d -o aethervm -g aethervm -m 0755 /srv/aether-vm/netflag",
                "runuser -u aethernet -- /usr/bin/python3 -I /srv/aether-net/aether-netproxy init-ca --config "
                "/srv/aether-net/netproxy.json",
                'install -o root -g root -m 0644 "$UNIT" /etc/systemd/system/aether-net.service',
                "install -o root -g root -m 0644 /srv/aether-vm/aether-vmctl /srv/aether-vm/aether-vmctl.m38",
                'install -o root -g root -m 0755 "$VMCTL" /srv/aether-vm/aether-vmctl',
                'install -o root -g root -m 0644 "$NFT" /etc/aether-net/fw.nft',
                'install -o root -g root -m 0644 "$UNIT" /etc/systemd/system/aether-net-fw.service',
                "rollback: sudo systemctl disable --now aether-net.service",
                "rollback: sudo install -o root -g root -m 0755 /srv/aether-vm/aether-vmctl.m38 /srv/aether-vm/aether-vmctl",
                "rollback: sudo systemctl disable --now aether-net-fw.service"):
            self.assertIn(line, script)
        # root never writes inside aethernet's own folders: the CA folders are made by aethernet (init-ca)
        self.assertNotIn("/var/lib/aether-net/ca", script.replace("/var/lib/aether-net/ca/ca.crt", "")
                         .replace("/var/lib/aether-net/ca/private (0700", ""))
        self.assertIn('[ "$(stat -c %U "$f")" = "$OWNER" ]', script)
        # 12-14 (review): A1 stops on an empty deny_addresses before installing anything
        check = script.index('["deny_addresses"] else 1)')
        self.assertLess(check, script.index("A1 1/6"))
        self.assertIn("deny_addresses is empty", script)


if __name__ == "__main__":
    unittest.main()
