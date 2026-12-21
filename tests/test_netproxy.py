"""M42: the VM's filtering proxy on the G16 (src/aether/vm/netproxy.py, docs/m42.md §2).

Everything runs on the Mac with no network: lab upstream servers on 127.0.0.1 (http and TLS, the TLS one with a
lab CA), a scripted resolver, the proxy listening on tcp:127.0.0.1 with an injected peer CID, and 127.0.0.0/8
treated as public only through the constructor's lab_networks (never a config key). The CA and per-host
certificates are minted with the openssl CLI (OpenSSL 3 and LibreSSL alike); those tests skip without one.
"""

import contextlib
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
                    upstream_cert=upstream.path(HOST), upstream_key=upstream.leaf_key, proxy_store=proxy,
                    upstream_store=upstream)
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
        if path == "/chunked-open":   # 12-20: googlevideo.com keeps the connection open after the last chunk
            self.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n"
                             b"6;x=1\r\n world\r\n0\r\n\r\n")
            self.wfile.flush()
            time.sleep(4)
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

    def do_OPTIONS(self):   # 12-21: a CORS preflight
        self._record()
        self._send(204, b"", [("Access-Control-Allow-Origin", "https://www.youtube.com"),
                              ("Access-Control-Allow-Methods", "POST")])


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


class KnownOwn:
    """In place of the own-address learner where a test is about something else: the address is known from the
    start and never goes stale (a constructor argument of Proxy, never a config key)."""

    def __init__(self, *addresses):
        self.addresses = {np.ipaddress.ip_address(a) for a in addresses}

    def start(self):
        pass

    def stop(self):
        pass

    def problem(self):
        return None

    def denies(self, ip):
        return ip in self.addresses

    def reserved(self, host):
        return False

    def texts(self):
        return [str(a) for a in self.addresses]

    def status(self):
        return {"state": "known", "kept": len(self.addresses)}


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
                    {"state_dir": "relative"}, {"tick": True}, {"version": 2}, {"requests_per_day": 1.5},
                    # the own-address learner: only https names, one voice per operator, and no value that
                    # would switch the check off quietly
                    {"own_address_services": "https://api.ipify.org/"},
                    {"own_address_services": ["http://api.ipify.org/"]},
                    {"own_address_services": ["https://api.ipify.org"]},
                    {"own_address_services": ["https://api.ipify.org:8443/"]},
                    {"own_address_services": ["https://user@api.ipify.org/"]},
                    {"own_address_services": ["https://api.ipify.org/?format=json"]},
                    {"own_address_services": ["https://192.168.0.1/"]},
                    {"own_address_services": ["https://router.lan/"]},
                    {"own_address_services": ["https://API.ipify.org/"]},
                    {"own_address_services": ["https://a.example.org/", "https://a.example.org/ip"]},
                    {"own_address_services": ["https://example.org/", "https://v4.example.org/"]},
                    {"own_address_services": [f"https://e{i}.example.org/" for i in range(9)]},
                    {"own_address_refresh": 5.0}, {"own_address_refresh": 86400.0},
                    {"own_address_max_age": 0.0}, {"own_address_max_age": 500.0},
                    {"own_address_max_age": 1e9}, {"own_address_keep_days": 0},
                    {"own_address_agree": 1}, {"own_address": False}, {"learn_own_address": 0}):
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

    def make(self, start=True, lab=True, http=None, tls=None, upstream_context=None, own=frozenset(),
             learner="known", **over):
        """``learner``: "known" (a KnownOwn: most tests are about something else), None (the real OwnAddress,
        through the lab upstreams), or an object."""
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
                         upstream_context=upstream_context, clock=lambda: self.now[0],
                         learner=KnownOwn() if learner == "known" else learner)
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


def site(**over):
    entry = {"name": "lab", "suffixes": ["aether-test.net"], "host_rate": 50.0, "host_burst": 200,
             "host_per_day": 1000, "requests_per_minute": 1000, "requests_per_day": 1000,
             "spike_requests_10s": 500, "max_body": 1000, "daily_bytes_out": 1024 * 1024}
    entry.update(over)
    return entry


class ChunkedEndTest(unittest.TestCase):
    BODY = b"5\r\nhello\r\n6;ext=1\r\n world\r\n0\r\nX-Trailer: 1\r\n\r\nNEXT"

    def test_the_end_is_found_however_the_bytes_are_split(self):
        whole = len(self.BODY) - 4
        for step in (1, 2, 3, 7, len(self.BODY)):
            with self.subTest(step=step):
                end, seen = np.ChunkedEnd(), 0
                for i in range(0, len(self.BODY), step):
                    got = end.feed(self.BODY[i:i + step])
                    if got is not None:
                        self.assertEqual(seen + got, whole)
                        break
                    seen += len(self.BODY[i:i + step])
                else:
                    self.fail("no end")

    def test_bad_framing_is_refused(self):
        for bad in (b"zz\r\n", b"5\r\nhelloXX\r\n", b"1" * 16 + b"\r\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(np.Refuse):
                    np.ChunkedEnd().feed(bad)


@needs_openssl
class BrowserSiteTest(ProxyCase):
    """12-20: YouTube in her VM's browser. A browser site is a browser's: its headers out, cookies back, POST to
    any path, its own budget; everything else as before, and the off flag makes it as before too."""

    BROWSER = (f"GET /watch?v=x HTTP/1.1\r\nHost: {HOST}\r\nUser-Agent: Mozilla/5.0 Firefox/128.0\r\n"
               "Cookie: VISITOR_INFO1_LIVE=abc; " + "p=" + "q" * 900 + "\r\nReferer: https://www.youtube.com/\r\n"
               "X-Goog-Visitor-Id: v1\r\nConnection: keep-alive\r\n\r\n")

    def test_a_browser_site_is_served_as_a_browser(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab, browser_sites=[site()])
        out = self.https(proxy, self.BROWSER.encode())
        self.assertTrue(out.startswith(b"HTTP/1.1 200"), out)
        self.assertIn(b"set-cookie: id=1", out.lower())
        self.assertNotIn(b"alt-svc", out.lower())
        sent = dict(lab.hits[-1]["headers"])
        self.assertEqual(sent["user-agent"], "Mozilla/5.0 Firefox/128.0")
        self.assertTrue(sent["cookie"].startswith("VISITOR_INFO1_LIVE=abc"))
        self.assertEqual((sent["referer"], sent["x-goog-visitor-id"], sent["connection"]),
                         ("https://www.youtube.com/", "v1", "close"))
        self.assertEqual(self.wait_lines(1)[0]["site"], "lab")

    def test_a_chunked_answer_ends_at_its_last_chunk_though_the_server_stays(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab)
        started = time.monotonic()
        out = self.https(proxy, f"GET /chunked-open HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
        self.assertLess(time.monotonic() - started, 1.5)   # not the 2 s idle timeout, not the server's 4 s
        self.assertTrue(out.endswith(b"0\r\n\r\n"), out)
        self.assertEqual(self.wait_lines(1)[0]["verdict"], "ok")

    def test_post_to_any_path_on_a_site_within_its_body_cap(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab, browser_sites=[site(max_body=10)])
        out = self.https(proxy, f"POST /youtubei/v1/player?key=k HTTP/1.1\r\nHost: {HOST}\r\n"
                                f"Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{{}}".encode())
        self.assertTrue(out.endswith(b"got 2"), out)
        big = self.https(proxy, f"POST /x HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 20\r\n\r\n{'x' * 20}".encode())
        self.assertEqual(self.code_of(big), "BODY")
        odd = self.https(proxy, f"POST /a/../b HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 1\r\n\r\nx".encode())
        self.assertEqual(self.code_of(odd), "METHOD")

    def test_a_cors_preflight_passes_on_a_site_only(self):
        """12-21 (M54 trial 5): YouTube's player asks jnn-pa.googleapis.com for its playback token with a CORS
        preflight first. Refused, the stream lacks its token and YouTube cuts it after the first segments."""
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab, browser_sites=[site()])
        preflight = (f"OPTIONS /$rpc/x HTTP/1.1\r\nHost: {HOST}\r\nOrigin: https://www.youtube.com\r\n"
                     f"Access-Control-Request-Method: POST\r\n\r\n").encode()
        out = self.https(proxy, preflight)
        self.assertIn(b"204", out.split(b"\r\n", 1)[0])
        self.assertIn(b"access-control-allow-origin", out.lower())
        self.assertEqual((lab.hits[-1]["command"], dict(lab.hits[-1]["headers"])["origin"]), ("OPTIONS", "https://www.youtube.com"))
        body = self.https(proxy, f"OPTIONS /x HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 1\r\n\r\nx".encode())
        self.assertEqual(self.code_of(body), "BODY")
        proxy.stop()
        proxy = self.make(tls=lab, browser_sites=[site(suffixes=["other-site.org"])])
        self.assertEqual(self.code_of(self.https(proxy, preflight)), "METHOD")

    def test_the_off_flag_and_other_hosts_keep_the_old_rules(self):
        lab = self.lab(tls=True)
        flag = self.tmp / "etc" / "BROWSER_OFF"
        proxy = self.make(tls=lab, browser_sites=[site(suffixes=["other-site.org"])], browser_off_flag=str(flag))
        self.https(proxy, self.BROWSER.encode())  # not a site: as before
        self.assertEqual({n for n, _ in lab.hits[-1]["headers"]}, {"host", "user-agent", "connection"})
        proxy.stop()
        proxy = self.make(tls=lab, browser_sites=[site()], browser_off_flag=str(flag))
        flag.write_text("")
        out = self.https(proxy, self.BROWSER.encode())
        self.assertNotIn(b"set-cookie", out.lower())
        self.assertEqual(dict(lab.hits[-1]["headers"])["user-agent"], np.USER_AGENT)
        post = self.https(proxy, f"POST /x HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: 1\r\n\r\nx".encode())
        self.assertEqual(self.code_of(post), "METHOD")

    def test_a_site_has_its_own_budget_and_spike_limit(self):
        lab = self.lab(tls=True)
        proxy = self.make(tls=lab, browser_sites=[site(requests_per_day=4)], requests_per_day=1,
                          spike_requests_10s=2)
        for _ in range(4):  # the global day (1) and spike (2) limits do not apply to the site
            self.assertTrue(self.https(proxy, self.BROWSER.encode()).startswith(b"HTTP/1.1 200"))
        self.assertEqual(self.code_of(self.https(proxy, self.BROWSER.encode())), "BUDGET")
        self.assertEqual(proxy.state["requests"], 0)
        proxy.stop()
        self.now[0] += 11  # the first five arrivals leave the site's 10 s window
        proxy = self.make(tls=lab, browser_sites=[site(spike_requests_10s=2)])
        outs = [self.https(proxy, self.BROWSER.encode()) for _ in range(3)]
        self.assertTrue(all(o.startswith(b"HTTP/1.1 200") for o in outs[:2]))
        self.assertFalse(outs[2].startswith(b"HTTP/1.1 200"))
        self.assertEqual(len(proxy.state["cuts"]), 1)  # the site's own spike limit cuts as the global one does

    def test_site_entries_are_checked(self):
        for bad in (site(suffixes=["com"]), site(host_rate=500.0), site(name=""), site(suffixes=[]),
                    {"name": "x"}, site(max_body=2 * 1024 * 1024), site(host_burst=True)):
            with self.subTest(bad=str(bad)[:60]):
                with self.assertRaises(np.SetupError):
                    self.config(browser_sites=[bad])
        with self.assertRaises(np.SetupError):
            self.config(browser_sites=[site(), site()])  # one name twice

    def test_the_shipped_youtube_config_passes(self):
        config = np.make_config(json.loads((G16 / "netproxy-youtube.json").read_text()))
        youtube = config["browser_sites"][0]
        self.assertIn("googlevideo.com", youtube["suffixes"])
        self.assertEqual(config["post_allow"], [])  # nothing else is loosened
        self.assertEqual({k: v for k, v in config.items() if k not in ("browser_sites", "connections_per_vm", "mint_rate")},
                         {k: v for k, v in np.DEFAULTS.items() if k not in ("browser_sites", "connections_per_vm", "mint_rate")})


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
        # 12-14: no address, learned or configured, is in the status: a state and counts
        self.assertNotIn("deny", status)
        self.assertEqual(status["own_address"], {"state": "known", "kept": 0, "manual": 0})
        denied = self.make(start=False, deny_addresses=["203.0.113.7"])
        self.assertEqual(denied.status()["own_address"]["manual"], 1)
        self.assertNotIn("203.0.113.7", json.dumps(denied.status()))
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
# The household's own public address (12-14: learned, because it is dynamic)
# ----------------------------------------------------------------------

ECHO = tuple(f"echo-{letter}.aether-test.net" for letter in "abcd")
X, Y, Z = "93.184.215.14", "151.101.1.69", "208.80.154.224"   # public addresses; nothing ever connects to them


class EchoHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        host = (self.headers.get("Host") or "").lower()
        self.server.hits.append({"host": host, "path": self.path,
                                 "headers": [(k.lower(), v) for k, v in self.headers.items()]})
        answer = self.server.answers.get(host)
        if callable(answer):
            answer = answer(self)
        if answer is None:        # down: the connection closes without an answer
            return
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class EchoLab:
    """One TLS server standing in for every IP-echo service: the certificate is picked by SNI (one per name, from
    the lab's upstream CA; an ``impostor`` gets one from a CA the proxy does not trust), the answer by Host."""

    def __init__(self, hosts=ECHO, impostors=()):
        cas = lab_cas()
        self.contexts = {}
        for host in hosts:
            store = cas["proxy_store" if host in impostors else "upstream_store"]
            path = store.certs / f"{'impostor-' if host in impostors else ''}{host}.pem"
            if not path.exists():
                store.mint(host, path)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(path), str(store.leaf_key))
            self.contexts[host] = context
        front = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        front.load_cert_chain(str(cas["upstream_cert"]), str(cas["upstream_key"]))

        def pick(sock, name, _context):
            if name in self.contexts:
                sock.context = self.contexts[name]

        front.sni_callback = pick
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), EchoHandler)
        self.server.hits = self.hits = []
        self.server.answers = self.answers = {}
        self.server.socket = front.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def say(self, *bodies, hosts=ECHO):
        """What each service answers, in order (bytes, (status, bytes), a callable, or None for "down")."""
        for host, body in zip(hosts, bodies):
            self.answers[host] = body.encode() if isinstance(body, str) else body

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class OwnAnswerTest(unittest.TestCase):

    def test_only_a_bare_public_ipv4_address_is_an_answer(self):
        for body in (b"93.184.215.14", b"93.184.215.14\n", b" 93.184.215.14\r\n", b"\n8.8.8.8\n"):
            self.assertEqual(str(np.parse_own_answer(body)), body.decode().strip())
        bad = [b"", b"\n", b"<html><body>93.184.215.14</body></html>", b"Your IP: 93.184.215.14",
               b"93.184.215.14, 8.8.8.8",
               b"93.184.215.14 8.8.8.8", b"93.184.215.14\n8.8.8.8\n", b'{"ip":"93.184.215.14"}', b"93.184.215",
               b"93.184.215.14.5", b"093.184.215.14", b"93.184.215.014", b"93.184.215.256", b"1.2.3.4a",
               b"0x5d.184.215.14", b"1572395790", b"2606:4700:4700::1111", b"::ffff:93.184.215.14",
               "９３.184.215.14".encode(), b"93.184.215.14\x00",
               # addresses that cannot be a household's public address
               b"192.168.0.1", b"10.0.0.1", b"127.0.0.1", b"100.64.0.1", b"169.254.169.254", b"0.0.0.0",
               b"224.0.0.1", b"255.255.255.255", b"203.0.113.7", b"198.51.100.1"]
        for body in bad:
            with self.subTest(body=body):
                with self.assertRaises(np.Refuse) as caught:
                    np.parse_own_answer(body)
                self.assertEqual(caught.exception.code, "OWN_ANSWER")
                self.assertNotIn("93.184", str(caught.exception))   # a message never repeats the answer

    def test_how_a_service_is_named(self):
        self.assertEqual(np.own_service("https://ifconfig.me/ip"), ("ifconfig.me", "/ip"))
        self.assertEqual([np.own_service(url) for url in np.DEFAULTS["own_address_services"]],
                         [("api.ipify.org", "/"), ("icanhazip.com", "/"), ("checkip.amazonaws.com", "/"),
                          ("ifconfig.me", "/ip")])
        for url in ("http://ifconfig.me/ip", "https://ifconfig.me", "https://ifconfig.me:443/ip", "https://1.1.1.1/",
                    "https://ifconfig.me/ip?x=1", "https://ifconfig.me/ip#x", "https://localhost/", "https://x.lan/",
                    "https://ifconfig.me/a b", "https://IFCONFIG.me/ip", "https://ifconfig.me./ip", 5, None):
            with self.subTest(url=url):
                with self.assertRaises(np.SetupError):
                    np.own_service(url)

    def test_blanking_an_address_in_what_a_guest_sent(self):
        hidden = ["203.0.113.7", "93.184.215.14"]
        for text, blanked in (("203.0.113.7", "<own-address>"),
                              ("/a?ip=203.0.113.7&b=93.184.215.14", "/a?ip=<own-address>&b=<own-address>"),
                              ("x.203.0.113.7.nip.io", "x.<own-address>.nip.io"),
                              ("'203.0.113.7': no literals", "'<own-address>': no literals"),
                              ("1203.0.113.7", "1203.0.113.7"), ("203.0.113.70", "203.0.113.70"),
                              # the dashed form of wildcard-DNS names (12-14 review)
                              ("x.203-0-113-7.sslip.io", "x.<own-address>.sslip.io"),
                              ("203-0-113-70.sslip.io", "203-0-113-70.sslip.io"),
                              ("203.0.113.8", "203.0.113.8"), ("example.com", "example.com")):
            self.assertEqual(np._blank(text, hidden), blanked)

    def test_the_bounds_of_the_learner_are_not_config(self):
        # what could switch the check off is a constant of the file or bounded by make_config, never a free key
        self.assertEqual((np.OWN_AGREE, np.OWN_SERVICES_MIN), (2, 3))
        config = np.make_config({})
        self.assertEqual((config["own_address_refresh"], config["own_address_max_age"],
                          config["own_address_keep_days"]), (300.0, 3600.0, 30))
        self.assertNotIn("Aether", np.OWN_USER_AGENT)   # the proxy's own requests do not name the project
        self.assertEqual(np.make_config({"own_address_services": []})["own_address_services"], [])
        self.assertEqual({key for key in np.DEFAULTS if key.startswith("own_")},
                         {"own_address_services", "own_address_refresh", "own_address_max_age",
                          "own_address_keep_days"})


@needs_openssl
class OwnCase(ProxyCase):

    def learner(self, *bodies, services=3, http=None, impostors=(), wait=True, **over):
        """A proxy with the real learner, asking ``services`` lab echo services that answer ``bodies``."""
        if not hasattr(self, "echo"):
            self.echo = EchoLab(impostors=impostors)
            self.addCleanup(self.echo.close)
        self.echo.say(*bodies)
        for host in ECHO:
            self.answers.setdefault(host, ["127.0.0.1"])
        proxy = self.make(http=http, tls=self.echo, learner=None,
                          own_address_services=[f"https://{host}/ip" for host in ECHO[:services]], **over)
        if wait:
            self.rounds(proxy, 1)
        return proxy

    def rounds(self, proxy, n, timeout=8.0):
        self.assertTrue(wait_until(lambda: proxy.learner.rounds >= n, timeout=timeout), proxy.learner.status())

    def later(self, proxy, seconds):
        """Let (the test's) time pass and wait for the round that it makes due."""
        before = proxy.learner.rounds
        self.now[0] += seconds
        self.rounds(proxy, before + 1)

    def own(self, proxy):
        return proxy.status()["own_address"]

    def status_file(self, proxy):
        proxy.flush(force=True)
        return json.loads((self.tmp / "state" / "status.json").read_text())

    def events(self):
        path = self.tmp / "log" / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def own_lines(self):
        return [line for line in self.lines() if line.get("own")]

    def assert_never_written(self, *addresses):
        """No file the proxy keeps (log, events, status, state, cut, certificates) holds the address, dotted or
        dashed, and no file or folder is named with it (a certificate's file is named for its host)."""
        forms = {form for address in addresses for form in (address, address.replace(".", "-"))}
        for path in self.tmp.rglob("*"):
            for form in forms:
                self.assertNotIn(form, str(path.relative_to(self.tmp)), path)
            if path.is_file():
                data = path.read_bytes()
                for form in forms:
                    self.assertNotIn(form.encode(), data, path)


class OwnAddressLearningTest(OwnCase):

    def test_two_services_that_agree(self):
        lab = self.lab()
        proxy = self.learner(X, X + "\n", services=2, http=lab)
        own = self.own(proxy)
        self.assertEqual({k: own[k] for k in ("state", "agreed", "answered", "asked", "failures", "kept", "changes",
                                              "changed", "manual")},
                         {"state": "known", "agreed": 2, "answered": 2, "asked": 2, "failures": 0, "kept": 1,
                          "changes": 0, "changed": None, "manual": 0})
        self.assertEqual((own["learned"], own["checked"]), (NOON, NOON))
        self.assertIsNone(proxy.gate())
        self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(X)))
        self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))   # and now the guest is served
        status = self.status_file(proxy)
        self.assertEqual((status["state"], status["off_by"], status["own_address"]["state"]), ("on", None, "known"))
        # what the services saw: the proxy's own fixed request, on the config's path
        self.assertEqual(sorted(hit["host"] for hit in self.echo.hits), list(ECHO[:2]))
        for hit in self.echo.hits:
            self.assertEqual(hit["path"], "/ip")
            self.assertEqual(sorted(hit["headers"]), sorted([("host", hit["host"]), ("user-agent", np.OWN_USER_AGENT),
                                                             ("accept", "text/plain"), ("accept-encoding", "identity"),
                                                             ("connection", "close")]))
        # the log: two lines of the proxy's own, then the guest's
        own_lines = self.wait_lines(3)[:2]
        for line in own_lines:
            self.assertEqual((line["own"], line["cid"], line["method"], line["scheme"], line["port"], line["path"],
                              line["status"], line["address"], line["verdict"]),
                             (True, None, "GET", "https", 443, "/ip", 200, "127.0.0.1", "ok"))
            self.assertIn(line["host"], ECHO[:2])
            self.assertNotIn("detail", line)
        self.assertEqual([e["what"] for e in self.events() if e["event"] == "own_address"], ["learned"])
        self.assert_never_written(X)

    def test_two_that_disagree_learn_nothing(self):
        lab = self.lab()
        proxy = self.learner(X, Y, services=2, http=lab)
        self.assertEqual(proxy.gate(), ("OFF", "own_address_unknown"))
        own = self.own(proxy)
        self.assertEqual((own["state"], own["learned"], own["agreed"], own["answered"], own["asked"], own["failures"],
                          own["kept"]), ("unknown", None, 0, 2, 2, 1, 0))
        for address in (X, Y):   # neither is taken on one service's word
            self.assertFalse(proxy.learner.denies(np.ipaddress.ip_address(address)))
        out = self.get(proxy)
        self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
        self.assertEqual(self.code_of(out), "OFF")
        self.assertIn(b"own_address_unknown", out)
        self.assertEqual(lab.hits, [])
        status = self.status_file(proxy)
        self.assertEqual((status["state"], status["off_by"], status["own_address"]["state"]),
                         ("off", "own_address_unknown", "unknown"))
        self.echo.say(X, X)
        self.later(proxy, 16)   # it asks again soon after a failed round
        self.assertIsNone(proxy.gate())
        self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))
        self.assert_never_written(X, Y)

    def test_one_liar_among_three(self):
        proxy = self.learner(X, Y, X)
        own = self.own(proxy)
        self.assertEqual((own["state"], own["agreed"], own["answered"], own["asked"], own["kept"]),
                         ("known", 2, 3, 3, 1))
        self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(X)))
        self.assertFalse(proxy.learner.denies(np.ipaddress.ip_address(Y)))   # a lie denies nothing

    def test_two_liars_that_agree_cannot_hide_the_address(self):
        # every address two services give is denied: a wrong pair adds an address, it never removes the right one
        proxy = self.learner(Y, X, Y, X, services=4)
        own = self.own(proxy)
        self.assertEqual((own["state"], own["agreed"], own["answered"], own["kept"]), ("known", 2, 4, 2))
        for address in (X, Y):
            self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(address)))

    def test_one_answer_with_another_address_closes_at_once(self):
        # 12-14 (review): the ISP changed the address and only one service can answer. That answer is evidence
        # that what the proxy knows may be old: it closes after that round, not an hour later. The answer is not
        # denied on one service's word (a liar alone denies nothing), but it is blanked in the log.
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab)
        self.echo.say(Y, None, None)
        self.later(proxy, 301)
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))
        own = self.own(proxy)
        self.assertEqual((own["state"], own["doubted"], own["blind"], own["failures"], own["learned"]),
                         ("stale", 1, 0, 1, NOON))
        self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(X)))
        self.assertFalse(proxy.learner.denies(np.ipaddress.ip_address(Y)))
        out = self.get(proxy)
        self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
        self.assertIn(b"own_address_stale", out)
        self.assertEqual(lab.hits, [])
        self.assertTrue(wait_until(lambda: "lost" in [e.get("what") for e in self.events()], timeout=3))
        self.assertIn(Y, proxy.learner.texts())   # blanked in the log, should a guest send it
        self.assertEqual(np._blank(f"x.{Y}.nip.io", proxy.learner.texts()), "x.<own-address>.nip.io")
        # two services agree on the new address: served again, and it is denied
        self.echo.say(Y, Y, None)
        self.later(proxy, 16)
        self.assertIsNone(proxy.gate())
        own = self.own(proxy)
        self.assertEqual((own["state"], own["doubted"], own["changes"], own["kept"]), ("known", 0, 1, 2))
        self.answers["new.aether-test.net"] = [Y]
        self.assertEqual(self.code_of(self.get(proxy, host="new.aether-test.net")), "OWN_ADDRESS")
        self.assertEqual(lab.hits, [])
        self.assert_never_written(X, Y)

    def test_answers_with_the_known_address_or_none_keep_it_known(self):
        # services that fail, or one that answers what is known, are no reason to close before the hour
        proxy = self.learner(X, X, X)
        for bodies in ((X, None, None), (None, None, None), (X, X, Z)):
            with self.subTest(bodies=bodies):
                self.echo.say(*bodies)
                self.later(proxy, 301)
                self.assertIsNone(proxy.gate())
                self.assertEqual((self.own(proxy)["state"], self.own(proxy)["doubted"]), ("known", 0))
        self.assertFalse(proxy.learner.denies(np.ipaddress.ip_address(Z)))   # outvoted, not even doubted

    def test_two_that_disagree_after_learning_close_until_two_agree(self):
        proxy = self.learner(X, X, None, None, services=4)
        self.echo.say(X, Y, None, None)
        self.later(proxy, 301)
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))
        self.assertEqual(self.own(proxy)["doubted"], 1)
        self.echo.say(X, X, None, None)
        self.later(proxy, 16)
        self.assertIsNone(proxy.gate())
        self.assertEqual((self.own(proxy)["doubted"], self.own(proxy)["changes"]), (0, 0))
        self.assertFalse(proxy.learner.denies(np.ipaddress.ip_address(Y)))
        self.assertEqual(proxy.learner.texts(), [X])

    def test_a_liar_cannot_fill_the_doubt_to_push_out_what_was_learned(self):
        proxy = self.learner(X, X, X)
        with mock.patch.object(np, "OWN_KEEP_MAX", 4):
            for n in range(10):
                proxy.learner._count({ECHO[0]: np.ipaddress.ip_address(f"8.8.{n}.8")}, 3)
            self.assertEqual(len(proxy.learner.doubt), 4)
        self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(X)))
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))

    def test_all_down_at_the_start_it_stays_closed_then_recovers(self):
        lab = self.lab()
        proxy = self.learner(None, None, None, http=lab)
        self.assertEqual(proxy.gate(), ("OFF", "own_address_unknown"))
        own = self.own(proxy)
        self.assertEqual((own["state"], own["answered"], own["asked"], own["failures"]), ("unknown", 0, 3, 1))
        for out in (self.get(proxy),
                    self.send(proxy, f"CONNECT {HOST}:443 HTTP/1.1\r\nHost: {HOST}:443\r\n\r\n".encode())):
            self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
            self.assertEqual(self.code_of(out), "OFF")
        self.assertEqual(lab.hits, [])
        self.assertEqual(self.lookups.count(HOST), 0)   # not even a lookup for the guest
        self.assertEqual(sorted((line["host"], line["verdict"]) for line in self.own_lines()),
                         [(host, "UPSTREAM") for host in ECHO[:3]])
        self.assertEqual(self.status_file(proxy)["off_by"], "own_address_unknown")
        self.assertTrue(wait_until(lambda: any(not line.get("own") for line in self.lines())))
        time.sleep(0.2)
        refused = [line for line in self.lines() if not line.get("own")]   # the guest's refusals: once a minute
        self.assertEqual([(line["verdict"], line["cid"]) for line in refused], [("OFF", 201)])
        self.assertIn("own_address_unknown", refused[0]["detail"])
        self.assertEqual(proxy.state["blocked"], 0)   # not the guest's doing
        self.later(proxy, 16)   # still down: the retries back off (15 s, 30 s, 60 s ... the refresh time)
        self.assertEqual(self.own(proxy)["failures"], 2)
        before = proxy.learner.rounds
        self.now[0] += 16
        time.sleep(0.4)
        self.assertEqual(proxy.learner.rounds, before)
        self.echo.say(X, X, X)
        self.later(proxy, 15)
        self.assertIsNone(proxy.gate())
        self.assertEqual(self.own(proxy)["agreed"], 3)
        self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))
        self.assertEqual([e["what"] for e in self.events() if e["event"] == "own_address"], ["learned"])

    def test_stale_after_an_hour_it_closes_then_recovers(self):
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab)
        self.assertIsNone(proxy.gate())
        self.echo.say(None, None, None)   # the services go away
        self.later(proxy, 301)
        self.assertIsNone(proxy.gate())   # ... which an agreement five minutes old survives
        self.assertEqual((self.own(proxy)["state"], self.own(proxy)["failures"]), ("known", 1))
        with socket.create_connection(proxy.address, timeout=8) as sock:   # a download is open when it goes stale
            sock.sendall(f"GET http://{HOST}/slow HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
            self.assertTrue(sock.recv(12).startswith(b"HTTP/1.1 200"))
            self.now[0] = NOON + 3601
            started = time.monotonic()
            recv_all(sock)
            self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))
        out = self.get(proxy)
        self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
        self.assertIn(b"own_address_stale", out)
        status = self.status_file(proxy)
        self.assertEqual((status["state"], status["off_by"], status["own_address"]["state"],
                          status["own_address"]["learned"]), ("off", "own_address_stale", "stale", NOON))
        self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(X)))   # what it knew stays denied
        self.assertTrue(wait_until(lambda: "lost" in [e.get("what") for e in self.events()], timeout=3))
        self.assertEqual(len(lab.hits), 1)
        self.assertTrue(wait_until(lambda: [l["verdict"] for l in self.lines() if l.get("path") == "/slow"] == ["OFF"]))
        self.assertTrue(wait_until(lambda: self.own(proxy)["failures"] == 2))   # it asked at once, in vain
        self.echo.say(X, X, X)
        self.later(proxy, 301)
        self.assertIsNone(proxy.gate())
        self.assertEqual(self.own(proxy)["learned"], self.now[0])
        self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))
        self.assertEqual([e["what"] for e in self.events() if e["event"] == "own_address"],
                         ["learned", "lost", "learned"])

    def test_a_clock_set_back_makes_it_stale_not_fresh(self):
        proxy = self.learner(X, X, X)
        self.echo.say(None, None, None)
        self.now[0] -= 7200
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))

    def test_an_address_change_keeps_the_old_one_denied(self):
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab)
        self.echo.say(Y, Y, Y)   # the ISP gave the household a new address
        self.later(proxy, 301)
        own = self.own(proxy)
        self.assertEqual((own["state"], own["kept"], own["changes"], own["changed"]),
                         ("known", 2, 1, self.now[0]))
        self.answers.update({"old.aether-test.net": [X], "new.aether-test.net": [Y]})
        for host in ("old.aether-test.net", "new.aether-test.net"):
            self.assertEqual(self.code_of(self.get(proxy, host=host)), "OWN_ADDRESS")
        self.assertEqual(lab.hits, [])
        self.assertEqual([e["what"] for e in self.events() if e["event"] == "own_address"], ["learned", "changed"])
        self.later(proxy, 301)   # the same address again is no change
        self.assertEqual(self.own(proxy)["changes"], 1)
        # ... and an address is forgotten only after own_address_keep_days, never the current one
        self.later(proxy, 31 * 86400)
        self.assertEqual(self.own(proxy)["kept"], 1)
        self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(Y)))
        self.assertFalse(proxy.learner.denies(np.ipaddress.ip_address(X)))
        self.assert_never_written(X, Y)

    def test_a_restart_learns_again_before_it_serves(self):
        lab = self.lab()
        first = self.learner(X, X, X, http=lab)
        self.assertTrue(self.get(first).startswith(b"HTTP/1.1 200"))
        first.stop()
        self.assert_never_written(X)   # nothing to reuse: the address was in memory only
        self.assertNotIn("own", json.loads((self.tmp / "state" / "state.json").read_text()))
        self.echo.say(None, None, None)
        second = self.learner(None, None, None, http=lab)
        self.assertEqual(second.gate(), ("OFF", "own_address_unknown"))   # a moment later, and yet not known
        self.assertEqual(self.code_of(self.get(second)), "OFF")
        self.assertEqual(len(lab.hits), 1)
        self.echo.say(X, X, X)
        self.later(second, 16)
        self.assertIsNone(second.gate())
        self.assertTrue(self.get(second).startswith(b"HTTP/1.1 200"))

    def test_answers_that_are_not_a_bare_address_do_not_count(self):
        proxy = self.learner(X, None, None, None, services=4)
        self.assertEqual(self.own(proxy)["state"], "unknown")
        page = f"<html><body>Your address is {X}</body></html>".encode()

        def chunked(handler):
            handler.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nd\r\n" + X.encode()
                                + b"\r\n0\r\n\r\n")

        def unsized(handler):   # no Content-Length: read to the close, and then it must still be only an address
            handler.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n" + X.encode() + b"\n")

        def unsized_long(handler):
            handler.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n" + X.encode() + b"\n" + b"x" * 500)

        def short(handler):
            handler.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n" + X.encode())

        cases = [(page, "OWN_ANSWER"), (f"{X}, {Y}", "OWN_ANSWER"), ("192.168.0.1", "OWN_ANSWER"),
                 ("2606:4700:4700::1111", "OWN_ANSWER"), ("", "OWN_ANSWER"), ((302, X.encode()), "OWN_ANSWER"),
                 ((500, X.encode()), "OWN_ANSWER"), ((200, X.encode() + b" " * 100), "OWN_ANSWER"),
                 (chunked, "OWN_ANSWER"), (unsized_long, "OWN_ANSWER"), (short, "OWN_ANSWER"), (None, "UPSTREAM")]
        for answer, verdict in cases:
            with self.subTest(answer=answer if not callable(answer) else answer.__name__):
                self.echo.say(X, answer)
                before = len(self.own_lines())
                self.assertFalse(proxy.learner.refresh())
                line = next(l for l in self.own_lines()[before:] if l["host"] == ECHO[1])
                self.assertEqual(line["verdict"], verdict, line)
                self.assertEqual(self.own(proxy)["answered"], 1)
        self.assertEqual(proxy.gate(), ("OFF", "own_address_unknown"))
        self.echo.say(X, unsized)
        self.assertTrue(proxy.learner.refresh())
        self.assertIsNone(proxy.gate())
        self.assert_never_written(X, Y)   # not even from the answers that were refused

    def test_a_service_that_hangs_costs_only_its_own_budget(self):
        def hang(handler):
            time.sleep(2.5)

        with mock.patch.object(np, "OWN_ROUND_SECONDS", 0.6):
            started = time.monotonic()
            proxy = self.learner(X, hang, X)
            self.assertLess(time.monotonic() - started, 2.4)
            own = self.own(proxy)
            self.assertEqual((own["state"], own["agreed"], own["answered"], own["asked"]), ("known", 2, 2, 3))
            self.assertTrue(wait_until(lambda: any(l["host"] == ECHO[1] for l in self.own_lines()), timeout=3))
            self.assertEqual(next(l for l in self.own_lines() if l["host"] == ECHO[1])["verdict"], "TIMEOUT")


class OwnAddressGuestTest(OwnCase):

    def test_the_guest_cannot_reach_the_household_s_own_address(self):
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab)
        # by literal: no IP literal is ever served
        for raw in (f"GET http://{X}/ HTTP/1.1\r\nHost: {X}\r\n\r\n",
                    f"CONNECT {X}:443 HTTP/1.1\r\nHost: {X}:443\r\n\r\n",
                    f"GET http://{X}:80/admin HTTP/1.1\r\nHost: {X}\r\n\r\n"):
            self.assertEqual(self.code_of(self.send(proxy, raw.encode())), "HOST_SYNTAX")
        # by a name that resolves to it, alone or among other answers
        self.answers.update({"home.aether-test.net": [X], "mixed.aether-test.net": ["127.0.0.1", X]})
        for host in ("home.aether-test.net", "mixed.aether-test.net"):
            out = self.get(proxy, host=host)
            self.assertTrue(out.startswith(b"HTTP/1.1 403"), out)
            self.assertEqual(self.code_of(out), "OWN_ADDRESS")
            self.assertNotIn(X.encode(), out)   # the refusal does not tell the guest the address
        # inside a tunnel: it opens (the name is fine), the request in it is refused before any connection
        head, tls = self.tunnel(proxy, host="home.aether-test.net")
        self.assertTrue(head.startswith(b"HTTP/1.1 200"), head)
        with tls:
            tls.sendall(b"GET /admin HTTP/1.1\r\nHost: home.aether-test.net\r\n\r\n")
            out = recv_all(tls)
        self.assertTrue(out.startswith(b"HTTP/1.1 403"), out)
        self.assertEqual(self.code_of(out), "OWN_ADDRESS")
        self.assertEqual(lab.hits, [])
        self.assertEqual(len(self.echo.hits), 3)   # only the learner's three requests ever reached an upstream
        # the log never holds the address, not even where the guest itself sent it
        literal = [line for line in self.wait_lines(9) if line["verdict"] == "HOST_SYNTAX"]
        self.assertEqual([(l["host"], l["detail"]) for l in literal],
                         [("<own-address>", "'<own-address>': IP literals are not served, only names")] * 3)
        out = self.send(proxy, f"GET http://{HOST}/find?ip={X}&x=1 HTTP/1.1\r\nHost: {X}\r\n\r\n".encode())
        self.assertEqual(self.code_of(out), "HOST_MISMATCH")
        hidden = self.wait_lines(10)[-1]
        self.assertEqual((hidden["path"], hidden["detail"]),
                         ("/find?ip=<own-address>&x=1", f"Host '<own-address>' is not {HOST}"))
        lines = [line for line in self.wait_lines(9) if line["verdict"] == "OWN_ADDRESS"]
        self.assertEqual([(l["host"], l["scheme"], l["address"]) for l in lines],
                         [("home.aether-test.net", "http", None), ("mixed.aether-test.net", "http", None),
                          ("home.aether-test.net", "https", None)])
        self.assertEqual(lines[0]["detail"], "home.aether-test.net resolves to the household's own public address")
        self.assertIn("OWN_ADDRESS", np.POLICY_BLOCKS)   # counted toward the "many blocked requests" cut
        self.assertEqual(len(proxy.state["blocked_recent"]), 7)
        self.assert_never_written(X)

    def test_an_optional_manual_list_still_denies_and_is_never_shown(self):
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab, deny_addresses=[Z + "/32"])
        self.answers["listed.aether-test.net"] = [Z]
        out = self.get(proxy, host="listed.aether-test.net")
        self.assertEqual(self.code_of(out), "DENIED_ADDRESS")
        self.assertNotIn(Z.encode(), out)
        self.assertEqual(self.own(proxy)["manual"], 1)
        self.assertEqual(self.code_of(self.send(proxy, f"CONNECT {Z}:443 HTTP/1.1\r\n\r\n".encode())), "HOST_SYNTAX")
        self.assertEqual(self.wait_lines(5)[-1]["host"], "<own-address>")
        self.assert_never_written(X, Z)

    def test_the_guest_cannot_use_the_echo_services(self):
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab)
        lookups, hits = list(self.lookups), len(self.echo.hits)
        raws = [f"GET http://{ECHO[0]}/ HTTP/1.1\r\nHost: {ECHO[0]}\r\n\r\n",
                f"GET http://{ECHO[1]}/ip HTTP/1.1\r\nHost: {ECHO[1]}\r\n\r\n",
                f"CONNECT {ECHO[0]}:443 HTTP/1.1\r\nHost: {ECHO[0]}:443\r\n\r\n",
                f"CONNECT v4.{ECHO[2]}:443 HTTP/1.1\r\nHost: v4.{ECHO[2]}:443\r\n\r\n",
                f"GET http://{ECHO[0].upper()}./ HTTP/1.1\r\nHost: {ECHO[0]}\r\n\r\n"]
        for raw in raws:
            out = self.send(proxy, raw.encode())
            self.assertTrue(out.startswith(b"HTTP/1.1 403"), out)
            self.assertEqual(self.code_of(out), "RESERVED_HOST")
        self.assertEqual(self.lookups, lookups)   # refused before any lookup,
        self.assertEqual(len(self.echo.hits), hits)   # any connection,
        self.assertEqual(list((self.tmp / "state" / "certs").glob("*echo*")), [])   # and any certificate
        # a Host header naming a service does not turn another request into one for it
        out = self.send(proxy, f"GET http://{HOST}/ HTTP/1.1\r\nHost: {ECHO[0]}\r\n\r\n".encode())
        self.assertEqual(self.code_of(out), "HOST_MISMATCH")
        # a service that is not in the config is an ordinary host (the fourth lab name here)
        self.assertFalse(proxy.learner.reserved(ECHO[3]))
        self.assertTrue(proxy.learner.reserved("x.y." + ECHO[0]))
        self.assertFalse(proxy.learner.reserved("not" + ECHO[0]))
        self.assertIn("RESERVED_HOST", np.POLICY_BLOCKS)
        self.assertEqual(lab.hits, [])

    def test_a_poisoned_lookup_or_a_forged_certificate_cannot_vote(self):
        # a: honest. b: its name resolves to a private address. c: answers with a certificate the proxy does not
        # trust (someone standing in for the service) and claims another address. d: honest.
        self.answers[ECHO[1]] = ["10.0.0.1"]
        proxy = self.learner(X, Y, Y, None, services=4, impostors=(ECHO[2],))
        own = self.own(proxy)
        self.assertEqual((own["state"], own["answered"], own["asked"]), ("unknown", 1, 4))
        verdicts = {line["host"]: line["verdict"] for line in self.own_lines()}
        self.assertEqual(verdicts, {ECHO[0]: "ok", ECHO[1]: "PRIVATE_ADDRESS", ECHO[2]: "UPSTREAM_TLS",
                                    ECHO[3]: "UPSTREAM"})
        self.assertEqual(sorted(hit["host"] for hit in self.echo.hits), [ECHO[0], ECHO[3]])
        self.echo.say(X, Y, Y, X)
        self.later(proxy, 16)
        own = self.own(proxy)
        self.assertEqual((own["state"], own["agreed"], own["answered"]), ("known", 2, 2))
        self.assertFalse(proxy.learner.denies(np.ipaddress.ip_address(Y)))
        # a service's name that resolves to the household's own address is not asked either
        self.answers[ECHO[0]] = [X]
        self.later(proxy, 301)
        self.assertEqual({line["host"]: line["verdict"] for line in self.own_lines()[-4:]}[ECHO[0]], "OWN_ADDRESS")
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))   # ... and the round does not count
        self.assertEqual(self.own(proxy)["blind"], 1)
        self.assert_never_written(X, Y)

    def test_two_that_agree_cannot_silence_the_honest_ones(self):
        # 12-14 (review): a and b lie, naming Y, an address of c's and d's names. Once Y is learned, c and d are
        # not asked (OWN_ADDRESS on their own names) and a and b would agree alone for ever. A round in which a
        # service could not be asked does not count: the proxy closes until every service is asked again.
        self.answers.update({ECHO[2]: ["127.0.0.1", Y], ECHO[3]: ["127.0.0.1", Y]})
        proxy = self.learner(Y, Y, X, X, services=4)
        self.assertIsNone(proxy.gate())   # the first round asked all four: X and Y are both learned
        self.assertEqual(self.own(proxy)["kept"], 2)
        self.echo.say(Y, Y, Z, Z)   # the household's address changes to Z
        self.later(proxy, 301)
        self.assertEqual({line["host"]: line["verdict"] for line in self.own_lines()[-4:]},
                         {ECHO[0]: "ok", ECHO[1]: "ok", ECHO[2]: "OWN_ADDRESS", ECHO[3]: "OWN_ADDRESS"})
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))
        own = self.own(proxy)
        self.assertEqual((own["state"], own["blind"], own["failures"], own["learned"]), ("stale", 2, 1, NOON))
        self.later(proxy, 7200)
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))
        # c's and d's names resolve elsewhere again: Z is learned
        self.answers.update({ECHO[2]: ["127.0.0.1"], ECHO[3]: ["127.0.0.1"]})
        self.later(proxy, 301)
        self.assertIsNone(proxy.gate())
        self.assertTrue(proxy.learner.denies(np.ipaddress.ip_address(Z)))
        self.assert_never_written(X, Y, Z)

    def test_the_learner_is_not_charged_to_the_guest_and_cannot_be_starved(self):
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab, requests_per_day=1, connections_per_vm=1, connections_total=1,
                             requests_per_minute=1, host_burst=1, host_rate=0.001)
        st = proxy.state
        self.assertEqual((st["requests"], st["bytes_in"], st["bytes_out"], st["hosts"], st["accepted"],
                          st["hosts_recent"], st["blocked"]), (0, 0, 0, {}, [], {}, 0))
        self.assertEqual(len(self.own_lines()), 3)
        self.assertGreater(min(line["bytes_in"] for line in self.own_lines()), 13)
        self.assertGreater(min(line["bytes_out"] for line in self.own_lines()), 60)
        self.assertTrue(self.get(proxy).startswith(b"HTTP/1.1 200"))
        self.assertEqual(self.code_of(self.get(proxy)), "BUDGET")   # the guest's day is used up ...
        with socket.create_connection(proxy.address, timeout=8) as held:   # ... and its one connection is taken
            self.assertTrue(wait_until(lambda: len(proxy.conns) == 1))
            self.assertEqual(self.code_of(self.send(proxy, b"")), "BUSY")
            self.later(proxy, 301)   # the learner still asks, and still learns
            self.assertEqual((self.own(proxy)["state"], self.own(proxy)["learned"]), ("known", self.now[0]))
            held.close()
        self.assertEqual(len(self.own_lines()), 6)
        self.assertEqual((st["requests"], len(st["hosts"])), (1, 1))
        self.assertEqual(proxy.status()["today"]["requests"], 1)
        self.assertNotIn(ECHO[0], st["hosts"])

    def test_while_the_network_is_off_nothing_is_asked(self):
        proxy = self.learner(X, X, X)
        flag = self.tmp / "netflag" / "OFF"
        for switch_on, switch_off, by in ((flag.touch, flag.unlink, ("OFF", "flag")),
                                          ((self.tmp / "etc" / "OFF").touch, (self.tmp / "etc" / "OFF").unlink,
                                           ("OFF", "root_flag")),
                                          (lambda: proxy.cut("BLOCKED"), (self.tmp / "state" / "cut.json").unlink,
                                           ("CUT", "BLOCKED"))):
            with self.subTest(by=by):
                switch_on()
                hits, rounds = len(self.echo.hits), proxy.learner.rounds
                self.now[0] += 4000   # long past the refresh time, and past the hour
                time.sleep(0.5)
                self.assertEqual((len(self.echo.hits), proxy.learner.rounds), (hits, rounds))   # off is off
                self.assertEqual(proxy.gate(), by)   # the switch is what the status names
                with self.assertRaises(np.Refuse):   # also for a request already on its way
                    proxy.own_fetch(ECHO[0], "/ip", 5.0)
                self.assertEqual(len(self.echo.hits), hits)
                switch_off()   # on again: stale at first, and it asks at once
                self.rounds(proxy, rounds + 1)
                self.assertIsNone(proxy.gate())
                self.assertEqual(len(self.echo.hits), hits + 3)

    def test_after_a_pause_it_asks_before_it_serves(self):
        # 12-14 (review): off for half an hour (less than the hour an agreement lasts): nobody was asked, so what
        # is known may be old. On again, nothing is served until a round has come back; one stuck service makes
        # that round last its budget, and the proxy stays closed meanwhile.
        release = threading.Event()
        self.addCleanup(release.set)

        def stuck(handler):
            release.wait(10)

        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab)
        flag = self.tmp / "netflag" / "OFF"
        flag.touch()
        self.echo.say(Y, Y, stuck)   # the address changed while the network was off
        self.now[0] += 1800
        time.sleep(0.3)
        rounds = proxy.learner.rounds
        flag.unlink()
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))
        out = self.get(proxy)
        self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
        self.assertIn(b"own_address_stale", out)
        self.assertTrue(wait_until(lambda: len(proxy.own_conns) == 1, timeout=5))   # the round is under way
        self.assertEqual(proxy.gate(), ("OFF", "own_address_stale"))
        release.set()
        self.rounds(proxy, rounds + 1)
        self.assertIsNone(proxy.gate())
        self.answers["new.aether-test.net"] = [Y]
        self.assertEqual(self.code_of(self.get(proxy, host="new.aether-test.net")), "OWN_ADDRESS")
        self.assertEqual(lab.hits, [])

    def test_a_short_pause_keeps_it_known(self):
        proxy = self.learner(X, X, X)
        flag = self.tmp / "netflag" / "OFF"
        flag.touch()
        self.now[0] += 500   # past a refresh, not past two
        time.sleep(0.3)
        flag.unlink()
        self.assertIsNone(proxy.gate())

    def test_names_that_spell_the_address_are_refused_before_anything_is_kept(self):
        # 12-14 (review): x.<address>.nip.io and <a-b-c-d>.sslip.io resolve to the address by their spelling.
        # They are refused before any lookup, certificate or entry in state.json, so the address reaches no file.
        lab = self.lab()
        proxy = self.learner(X, X, X, http=lab, deny_addresses=[Z + "/32"])
        dashed = X.replace(".", "-")
        certs = sorted((self.tmp / "state" / "certs").glob("*"))
        names = [f"x.{X}.sslip.aether-test.net", f"{dashed}.sslip.aether-test.net", f"{Z}.nip.aether-test.net"]
        for host in names:
            self.answers[host] = [X]
            for raw in (f"GET http://{host}/ HTTP/1.1\r\nHost: {host}\r\n\r\n",
                        f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n"):
                with self.subTest(raw=raw.split(" ")[0], host=host.split(".")[0]):
                    out = self.send(proxy, raw.encode())
                    self.assertTrue(out.startswith(b"HTTP/1.1 403"), out)
                    self.assertEqual(self.code_of(out), "OWN_ADDRESS")
                    for form in (X, dashed, Z):
                        self.assertNotIn(form.encode(), out)
        self.assertFalse(set(names) & set(self.lookups))
        self.assertEqual(sorted((self.tmp / "state" / "certs").glob("*")), certs)
        self.assertEqual((proxy.state["hosts"], proxy.state["hosts_recent"]), ({}, {}))
        lines = [line for line in self.wait_lines(9) if line["verdict"] == "OWN_ADDRESS"]
        self.assertEqual(sorted({line["host"] for line in lines}),
                         ["<own-address>.nip.aether-test.net", "<own-address>.sslip.aether-test.net",
                          "x.<own-address>.sslip.aether-test.net"])
        self.assertEqual(lab.hits, [])
        proxy.flush(force=True)
        self.assert_never_written(X, Z)

    def test_a_switch_closes_a_request_of_the_learner_that_is_under_way(self):
        release = threading.Event()

        def wait(handler):
            release.wait(5)

        proxy = self.learner(X, X, X)
        self.echo.say(wait, wait, wait)
        self.addCleanup(release.set)
        self.now[0] += 301
        self.assertTrue(wait_until(lambda: len(proxy.own_conns) == 3 and len(self.echo.hits) == 6, timeout=5))
        self.assertEqual(proxy.status()["connections"], 0)   # the proxy's own are not the guest's connections
        started = time.monotonic()
        (self.tmp / "netflag" / "OFF").touch()
        self.rounds(proxy, 2, timeout=4)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(sorted(l["verdict"] for l in self.own_lines()[3:]), ["OFF", "OFF", "OFF"])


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
        # no echo services: a proxy started from this config asks nobody (the tests use no network) and so
        # never learns its own address: it stays closed
        config = {"listen_port": 13128, "allowed_cids": [[77, 77]], "state_dir": str(self.tmp / "state"),
                  "log_dir": str(self.tmp / "log"), "flag_dir": str(self.tmp / "netflag"),
                  "root_flag": str(self.tmp / "OFF"), "openssl": OPENSSL or "/usr/bin/openssl",
                  "own_address_services": []}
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

    def test_the_service_needs_the_own_address_learner(self):
        # 12-14: the household's address is dynamic. The service no longer wants it written into deny_addresses
        # (that list may be empty); it must be able to learn it: three echo services, two of which must agree
        args = SimpleNamespace(test=False, listen=None, test_cid=None, max_seconds=None)
        two = ["https://a.example.org/", "https://b.example.org/"]
        for services in ([], two):
            with self.subTest(services=services):
                with mock.patch.object(np, "check_install"), mock.patch.object(np, "Proxy") as proxy:
                    with self.assertRaises(np.SetupError) as caught:
                        np._serve_main(args, self.write_config(own_address_services=services))
                    self.assertIn("own_address_services has fewer than 3", str(caught.exception))
                    proxy.assert_not_called()
                with self.assertRaises(np.SetupError):   # a hand-kept list does not stand in for the learner
                    np.check_service_config(np.make_config({"own_address_services": services,
                                                            "deny_addresses": ["203.0.113.7/32"]}))
        np.check_service_config(np.make_config({"deny_addresses": []}))   # the shipped shape: four services
        np.check_service_config(np.make_config({"own_address_services": two + ["https://c.example.org/"]}))
        self.assertEqual(len(np.DEFAULTS["own_address_services"]), 4)
        # the command line: check-config takes the thin config, check-config --service (net-setup.sh) does not
        thin = str(self.write_config())
        self.assertEqual(run_cli("check-config", "--config", thin).returncode, 0)
        refused = run_cli("check-config", "--service", "--config", thin)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("own_address_services has fewer than 3", refused.stderr)
        shipped = run_cli("check-config", "--service", "--config", str(G16 / "netproxy.json"))
        self.assertEqual(shipped.returncode, 0, shipped.stderr)
        self.assertIn("for the service too", shipped.stdout)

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
            # with no echo service to ask it never learns its own address, and so serves nothing at all
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
                out = recv_all(sock)
            self.assertTrue(out.startswith(b"HTTP/1.1 503"), out)
            self.assertIn(b"X-Aether-Net: OFF", out)
            self.assertIn(b"own_address_unknown", out)
            status = json.loads((self.tmp / "state" / "status.json").read_text())
            self.assertEqual((status["state"], status["off_by"], status["own_address"]["state"]),
                             ("off", "own_address_unknown", "unknown"))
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
        # 12-14: A1 no longer asks for the WAN address (it is dynamic; deny_addresses may be empty). It stops,
        # before installing anything, on a config with which the service could not learn that address
        check = script.index('runuser -u "$OWNER" -- /usr/bin/python3 -I "$PROXY" check-config --service --config '
                             '"$CONFIG"')
        self.assertLess(check, script.index("A1 1/6"))
        self.assertIn("|| die", script[check:check + 200])
        self.assertIn('[ "$OWNER" != root ] || die', script)
        # 12-14 (review): the script runs as root and aether-netproxy refuses root (every subcommand), so every
        # line that runs it drops to another user first
        for line in script.splitlines():
            code = line.split("#", 1)[0]
            if ("$PROXY" in code or "/srv/aether-net/aether-netproxy" in code) and "python3" in code:
                with self.subTest(line=line):
                    self.assertTrue(code.strip().startswith("runuser -u "), line)
        self.assertNotIn('["deny_addresses"]', script)
        self.assertNotIn("WAN-IP", script)
        self.assertIn("/var/lib/aether-net/status.json", script)   # A1 6/6 shows whether the address is learned

    def test_the_live_test_never_prints_the_address(self):
        # 12-14 (review): a case that fails because the proxy did not blank the address must not print it
        import importlib.util
        spec = importlib.util.spec_from_file_location("net_livetest_probe", G16 / "net_livetest.py")
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        live._HIDE.append(X)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            live.record("case", "blanked", f"log hosts ['{X}', 'x.{X}.nip.io']", False, detail={"host": X})
        self.assertNotIn(X, out.getvalue())
        self.assertNotIn(X, json.dumps(live.RESULTS))
        self.assertIn("<LEAKED>", out.getvalue())
        self.assertIn('host blanked in {sum(blanked)}', (G16 / "net_livetest.py").read_text())

    def test_every_subcommand_refuses_root(self):
        # what the setup script must work around (runuser above): the refusal itself stays
        shipped = str(G16 / "netproxy.json")
        with mock.patch.object(np.os, "geteuid", return_value=0), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(np.main(["check-config", "--service", "--config", shipped]), 2)
            self.assertEqual(np.main(["init-ca", "--config", shipped]), 2)
        self.assertIn("never runs as root", err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(np.main(["check-config", "--service", "--config", shipped]), 0)


if __name__ == "__main__":
    unittest.main()


class UpstreamAlpnTest(unittest.TestCase):
    """12-15 05:07, her first session online: all 9 requests to en.wikipedia.org got 403. Python's TLS hello with
    ALPN "http/1.1" is refused by Wikimedia; without ALPN it is served (measured on the G16, 3 of 3 each way)."""

    def test_the_upstream_context_offers_no_alpn(self):
        calls = []
        real = ssl.SSLContext.set_alpn_protocols
        with mock.patch.object(ssl.SSLContext, "set_alpn_protocols",
                               lambda self, protocols: (calls.append(protocols), real(self, protocols))):
            context = np.default_upstream_context()
        self.assertEqual(calls, [])
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

