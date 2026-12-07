"""M9 — Networked Aether: the Internet, but not the host or the LAN."""

import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from helpers import wait_until
from test_m2 import Probe, RoleModel, call

from aether.app.application import Application, default_policy
from aether.components.lm import ModelReply
from aether.core import AetherCore
from aether.network import Blocked, Firewall, Gateway, Network, is_public, readable
from aether.security import AuditLog, SecurityCore

LAB = "127.0.0.0/8"   # the test server's network, treated as "public" only in lab firewalls

PAGES = {
    "/": (200, "text/html", "<html><head><title>Lab page</title><script>evil()</script></head>"
                            "<body><h1>Hello</h1><p>Some <b>text</b>.</p><a href='/next'>Next page</a></body></html>"),
    "/plain": (200, "text/plain", "just text"),
    "/big": (200, "text/plain", "x" * 5000),
    "/binary": (200, "application/octet-stream", "\x00\x01\x02"),
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.hits.append((self.path, self.headers.get("Host"), self.headers.get("Cookie")))
        if self.path.startswith("/redirect"):
            target = self.path.split("to=", 1)[1]
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()
            return
        if self.path == "/loop":
            self.send_response(301)
            self.send_header("Location", "/loop")
            self.end_headers()
            return
        if self.path == "/slow":
            time.sleep(2)
        status, kind, body = PAGES.get(self.path, (404, "text/plain", "not found"))
        data = body.encode("latin-1")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Resolver:
    """Names the tests control; records every lookup."""

    def __init__(self, answers):
        self.answers = answers
        self.lookups = []

    def resolve(self, host, port):
        self.lookups.append(host)
        answer = self.answers[host]
        return answer.pop(0) if isinstance(answer, list) and answer and isinstance(answer[0], list) else answer


class LabServer:
    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.hits = []
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def lab_gateway(answers, **options):
    firewall = Firewall(lab_networks=(LAB,), ports=options.pop("ports"), own_addresses=frozenset())
    return Gateway(firewall, Resolver(answers), **options)


class AddressTest(unittest.TestCase):

    def test_only_global_addresses_are_public(self):
        refused = ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1",
                   "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1",
                   "::ffff:10.0.0.1", "2002:c0a8:0101::1", "198.51.100.1", "::"]
        allowed = ["93.184.215.14", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8"]
        self.assertEqual([a for a in refused if is_public(a)], [])
        self.assertEqual([a for a in allowed if not is_public(a)], [])

    def test_urls_that_never_leave(self):
        firewall = Firewall(deny_domains=("*.internal", "metadata.*"), own_addresses=frozenset())
        cases = {
            "file:///etc/passwd": "SCHEME", "ftp://example.com/": "SCHEME", "gopher://x/": "SCHEME",
            "http://example.com:22/": "PORT", "http://example.com:8080/": "PORT",
            "http://user:pw@example.com/": "CREDENTIALS", "http:///nohost": "BAD_URL",
            "http://db.internal/": "DOMAIN", "http://metadata.google.internal/": "DOMAIN",
            "http://example.com:99999/": "BAD_URL",
        }
        for url, code in cases.items():
            with self.subTest(url=url):
                with self.assertRaises(Blocked) as caught:
                    firewall.check_url(url)
                self.assertEqual(caught.exception.code, code)

    def test_mixed_answers_and_own_addresses(self):
        firewall = Firewall(lab_networks=("198.51.100.0/24",), own_addresses=frozenset({"198.51.100.7"}))
        self.assertEqual(firewall.check_addresses("ok.test", ["198.51.100.1"]), "198.51.100.1")
        with self.assertRaises(Blocked) as mixed:
            firewall.check_addresses("evil.test", ["198.51.100.1", "10.0.0.1"])
        self.assertEqual(mixed.exception.code, "PRIVATE_ADDRESS")
        with self.assertRaises(Blocked) as own:
            firewall.check_addresses("me.test", ["198.51.100.7"])
        self.assertEqual(own.exception.code, "HOST_ADDRESS")


class GatewayTest(unittest.TestCase):

    def setUp(self):
        self.lab = LabServer().__enter__()
        self.addCleanup(self.lab.__exit__)
        self.base = f"http://site.test:{self.lab.port}"

    def gateway(self, answers=None, **options):
        answers = answers or {"site.test": ["127.0.0.1"]}
        return lab_gateway(answers, ports=(self.lab.port,), **options)

    def test_the_real_firewall_never_reaches_this_machine(self):
        """A public-looking name pointing at localhost is refused before any connection."""
        gateway = Gateway(Firewall(ports=(self.lab.port,)), Resolver({"site.test": ["127.0.0.1"]}))
        with self.assertRaises(Blocked) as caught:
            gateway.fetch(self.base + "/")
        self.assertIn(caught.exception.code, ("PRIVATE_ADDRESS", "HOST_ADDRESS"))
        self.assertEqual(self.lab.server.hits, [])

    def test_reads_a_page(self):
        response = self.gateway().fetch(self.base + "/")
        page = readable(response)
        self.assertEqual((page["status"], page["title"]), (200, "Lab page"))
        self.assertIn("Hello", page["text"])
        self.assertNotIn("evil", page["text"])
        self.assertEqual(page["links"], [{"text": "Next page", "url": self.base + "/next"}])
        self.assertIn("Untrusted", page["note"])
        path, host, cookie = self.lab.server.hits[0]
        self.assertEqual((path, host, cookie), ("/", f"site.test:{self.lab.port}", None))

    def test_every_redirect_hop_is_checked(self):
        gateway = self.gateway({"site.test": ["127.0.0.1"], "evil.test": ["10.0.0.1"]})
        with self.assertRaises(Blocked) as caught:
            gateway.fetch(f"{self.base}/redirect?to=http://evil.test:{self.lab.port}/")
        self.assertEqual(caught.exception.code, "PRIVATE_ADDRESS")
        with self.assertRaises(Blocked) as scheme:
            gateway.fetch(f"{self.base}/redirect?to=file:///etc/passwd")
        self.assertEqual(scheme.exception.code, "SCHEME")
        with self.assertRaises(Blocked) as loop:
            gateway.fetch(self.base + "/loop")
        self.assertEqual(loop.exception.code, "TOO_MANY_REDIRECTS")
        followed = gateway.fetch(f"{self.base}/redirect?to=/plain")
        self.assertEqual((followed.body, len(followed.redirects)), ("just text", 1))

    def test_dns_rebinding_is_not_used(self):
        """The name is resolved once per hop and the vetted address is the one connected to."""
        resolver_answers = {"site.test": [["127.0.0.1"], ["10.9.9.9"]]}
        gateway = self.gateway(resolver_answers)
        response = gateway.fetch(self.base + "/plain")
        self.assertEqual((response.body, response.address), ("just text", "127.0.0.1"))
        self.assertEqual(gateway.resolver.lookups, ["site.test"])
        with self.assertRaises(Blocked):  # the next lookup gets the private answer, and is refused
            gateway.fetch(self.base + "/plain")

    def test_limits(self):
        gateway = self.gateway(max_bytes=1000, timeout=0.5)
        big = gateway.fetch(self.base + "/big")
        self.assertEqual((len(big.body), big.truncated), (1000, True))
        binary = gateway.fetch(self.base + "/binary")
        self.assertIsNone(binary.body)
        with self.assertRaises(Blocked) as method:
            gateway.fetch(self.base + "/", method="POST")
        self.assertEqual(method.exception.code, "METHOD")
        with self.assertRaises(Blocked) as slow:
            gateway.fetch(self.base + "/slow")
        self.assertEqual(slow.exception.code, "TIMEOUT")


class NetworkComponentTest(unittest.TestCase):

    def test_only_chat_may_use_the_network(self):
        with LabServer() as lab:
            gateway = lab_gateway({"site.test": ["127.0.0.1"], "router.test": ["192.168.1.1"]}, ports=(lab.port,))
            core = AetherCore(SecurityCore(default_policy(), audit=AuditLog()))
            core.register(Network(gateway))
            probes = {n: Probe(n, subscribe=("Network.Blocked",) if n == "User" else ())
                      for n in ("AetherLM", "Cognition", "Operator", "User")}
            for probe in probes.values():
                core.register(probe)
            with core:
                fetch = lambda who, url: probes[who].request("Network.Fetch", {"url": url}).wait(5)  # noqa: E731
                chat = fetch("AetherLM", f"http://site.test:{lab.port}/plain")
                inner = fetch("Cognition", f"http://site.test:{lab.port}/plain")
                operator = fetch("Operator", f"http://site.test:{lab.port}/plain")
                router = fetch("AetherLM", f"http://router.test:{lab.port}/admin")
                status = probes["User"].request("Network.Status", None).wait(5)

        self.assertEqual(chat.value["text"], "just text")
        self.assertEqual((inner.code, operator.code), ("NO_PERMISSION", "NO_PERMISSION"))
        self.assertEqual(router.code, "PRIVATE_ADDRESS")
        self.assertEqual(status.value["counts"], {"fetched": 1, "blocked": 1})
        self.assertEqual(len(lab.server.hits), 1)


class ChatNetworkTest(unittest.TestCase):

    def test_chat_reads_the_web_and_internal_work_cannot(self):
        with LabServer() as lab:
            model = RoleModel(task_replies=[], chat_replies=[
                call("Network__Fetch", url=f"http://site.test:{lab.port}/"),
                ModelReply("The page says Hello."),
            ])
            gateway = lab_gateway({"site.test": ["127.0.0.1"]}, ports=(lab.port,))
            with tempfile.TemporaryDirectory() as tmp:
                app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", autonomy=True,
                                  network=gateway)
                with app:
                    reply = app.chat("what is on site.test?", timeout=10)
                    actions = list(app.ui.last_actions)
                    internal = {c.name for c in app.core._capabilities_for("Cognition")}
            offline = Application(RoleModel([], []), workspace=Path(tmp) / "ws2", data_dir=":memory:")

        self.assertEqual(reply, "The page says Hello.")
        self.assertEqual(actions, ["Network.Fetch:COMPLETED"])
        self.assertIn("Hello", model.chat_calls[1]["messages"][-1]["content"])
        self.assertFalse({n for n in internal if n.startswith("Network.")})
        self.assertIsNone(offline.network)


@unittest.skipUnless(os.environ.get("AETHER_LIVE_NET") == "1", "set AETHER_LIVE_NET=1 to reach the Internet")
class LiveTest(unittest.TestCase):

    def test_a_public_page(self):
        page = readable(Gateway().fetch("https://example.com/"))
        self.assertEqual(page["status"], 200)
        self.assertIn("Example Domain", page["title"])


if __name__ == "__main__":
    unittest.main()
