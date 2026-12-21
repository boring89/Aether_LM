#!/usr/bin/python3 -I
"""aether-netproxy: the only way from an online VM to the internet (M42, docs/m42.md §2).

Installed on the G16 as /srv/aether-net/aether-netproxy and run by the system user ``aethernet`` under
scripts/g16/aether-net.service. It listens on vsock port 3128 only (no TCP listener anywhere), serves only
guests whose kernel-stamped CID is in the allowed ranges (200-215: the VMs aether-vmctl starts with --net),
and lets them make plain public HTTP(S) requests, one per connection:

- ``CONNECT host:443`` -> TLS is always terminated with a per-host certificate from the proxy's own CA (the CA
  is trusted only inside golden-net; its key never leaves the G16); the SNI must equal the CONNECT host; ONE
  origin-form HTTP/1.1 request is read inside; or
- ``GET http://host/path HTTP/1.1`` (absolute form, port 80 only).

Methods GET and HEAD; POST only for the root-owned allowlist (empty by default). The request is re-serialised
from an allowlist of headers with a generic User-Agent; after it, the guest is never read again (no two-way
tunnel, no pipelining). The host name is checked before any lookup, resolved once (IPv4 only, as an FQDN with
a trailing dot), every answer must be public and not the G16's own, the household's own public address or a
denied address, and the connection is pinned to the vetted address. Upstream TLS is verified against the system
store. Every request is logged.

The household's own public (WAN) address is learned, not configured (12-14: it is a dynamic address): the proxy
asks a few plain-text IP-echo services over verified HTTPS, takes an address only when two of them agree, asks
again every few minutes, and denies every address it learned (OWN_ADDRESS). Until it knows the address, when
what it knows is older than an hour, when nobody was asked for two refreshes, and when an answer without an
agreement names another address, it serves nothing (503, off_by own_address_unknown / own_address_stale).
The address is kept in memory only: the proxy never writes it to the log, the status, the state or stderr; a
guest's request that spells it (dotted or dashed, in a name, a path or a header) is refused or blanked.

Limits (response size, daily volume, request rates, per-host politeness, connections), four off switches
(the Mac's AETHER_VM_NET, the netflag folder, the root-owned /etc/aether-net/OFF, stopping the service) and an
automatic cut on anomalies. Every switch fails closed: a flag that cannot be read counts as OFF, a cut file that
cannot be read counts as a cut, and a state file that cannot be read stops the proxy from starting.

Standard library only, no imports from the aether package (one file is all the G16 gets), Python 3.12+.

  aether-netproxy init-ca [--config F] [--new]      make the CA (openssl CLI), print its SHA-256 fingerprint
  aether-netproxy check-config [--config F] [--service]
                                                     check a config (net-setup.sh does, before installing it;
                                                     --service: also what the service itself demands)
  aether-netproxy serve [--config F]                 the service
  aether-netproxy serve --test --config F --max-seconds N [--listen tcp:127.0.0.1:0|unix:PATH --test-cid N]
      the pre-root live test (docs/m42.md §9): no ownership check, but never port 3128, never the service's
      config, state or log paths, only single CIDs, and a hard time limit.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

VERSION = 1
SERVICE_PORT = 3128
DEFAULT_CONFIG = Path("/srv/aether-net/netproxy.json")
DEFAULT_STATE_DIR = "/var/lib/aether-net"
DEFAULT_LOG_DIR = "/var/log/aether-net"
USER_AGENT = "Aether/0.9 (local research agent)"   # the gateway's generic one (M9, M32): no contact details
CA_NAME = "Aether VM proxy CA (G16)"
MB = 1024 * 1024

DEFAULTS = {
    "version": 1,
    "listen_port": SERVICE_PORT,
    "allowed_cids": [[200, 215]],
    "state_dir": DEFAULT_STATE_DIR,
    "log_dir": DEFAULT_LOG_DIR,
    "flag_dir": "/srv/aether-vm/netflag",
    "root_flag": "/etc/aether-net/OFF",
    "openssl": "/usr/bin/openssl",
    "user_agent": USER_AGENT,
    "deny_addresses": [],          # an optional extra: networks never to connect to (DENIED_ADDRESS)
    # the household's own public address is learned from these (two must agree) and denied (OWN_ADDRESS); the
    # guest may not use them (RESERVED_HOST). An empty list is not "off": the proxy then never learns the
    # address and serves nothing.
    "own_address_services": ["https://api.ipify.org/", "https://icanhazip.com/",
                             "https://checkip.amazonaws.com/", "https://ifconfig.me/ip"],
    "own_address_refresh": 300.0,  # seconds between two rounds of asking
    "own_address_max_age": 3600.0,  # seconds an agreement stays good; older than this, nothing is served
    "own_address_keep_days": 30,   # how long an address once learned stays denied (while the proxy runs)
    "post_allow": [],              # [{"host": "...", "path": "/prefix", "max_body": 65536}]
    # 12-20 (the user's yes: YouTube in her VM's browser): sites a real browser may use as a browser, each with
    # its own budget. On their hosts the guest's own headers (User-Agent, cookies, Referer, Origin, X-*) go out,
    # Set-Cookie comes back, POST is allowed to any path, and their requests count against the site's limits,
    # not the global ones (a page load is a hundred requests in a few seconds). Every other host is as before.
    # Off: the root-owned browser_off_flag, or the list empty (the default).
    "browser_sites": [],
    "browser_off_flag": "/etc/aether-net/BROWSER_OFF",
    "max_response_bytes": 200 * MB,
    "daily_bytes_in": 2048 * MB,
    "daily_bytes_out": 4 * MB,
    "requests_per_day": 5000,
    "requests_per_hour": 1000,
    "requests_per_minute": 120,
    "host_rate": 2.0,
    "host_burst": 10,
    "host_per_day": 1000,
    "connections_per_vm": 8,
    "connections_total": 16,
    "url_max": 2048,
    "head_max": 16384,
    "headers_max": 64,
    "head_timeout": 10.0,
    "idle_timeout": 30.0,
    "request_timeout": 300.0,
    "mint_rate": 2.0,
    "cert_days": 30,
    "cert_renew_days": 7,
    "cert_cache_max": 5000,
    "log_keep_days": 30,
    "log_cap_bytes": 50 * MB,
    "spike_bytes_10min": 1024 * MB,
    "spike_requests_10s": 50,
    "hosts_per_hour": 100,
    "hosts_per_day": 400,
    "blocked_per_10min": 20,
    "restarts_per_hour": 5,
    "cut_hours": 6.0,
    "sticky_hours": 24.0,
    "tick": 1.0,
}

# verdict code -> the HTTP status the guest gets (codes without one only close the connection)
HTTP_STATUS = {
    "BAD_REQUEST": 400, "BODY": 400, "HOST_MISMATCH": 400,
    "PRIVATE_ADDRESS": 403, "HOST_ADDRESS": 403, "DENIED_ADDRESS": 403, "OWN_ADDRESS": 403, "RESERVED_HOST": 403,
    "PORT": 403, "HOST_SYNTAX": 403,
    "UPGRADE": 403, "METHOD": 405, "TIMEOUT": 504, "URL_TOO_LONG": 414, "RATE": 429,
    "DNS_FAILED": 502, "UPSTREAM": 502, "UPSTREAM_TLS": 502, "UPSTREAM_PROTOCOL": 502, "MINT": 502,
    "BUDGET": 503, "OFF": 503, "CUT": 503, "BUSY": 503,
}
REASONS = {400: "Bad Request", 403: "Forbidden", 405: "Method Not Allowed", 408: "Request Timeout",
           414: "URI Too Long", 429: "Too Many Requests", 502: "Bad Gateway", 503: "Service Unavailable",
           504: "Gateway Timeout"}
# 12-14 (feasibility review): only policy refusals count toward the "many blocked requests" cut; a script
# trying dead hosts (DNS_FAILED), bad certificates (UPSTREAM_TLS) or big files (CUT_SIZE) is not an attack
POLICY_BLOCKS = frozenset({"PRIVATE_ADDRESS", "HOST_ADDRESS", "DENIED_ADDRESS", "OWN_ADDRESS", "RESERVED_HOST",
                           "PORT", "METHOD", "BODY", "SNI_MISMATCH", "HOST_SYNTAX", "HOST_MISMATCH", "REFUSED_CID"})
NOT_BLOCKS = frozenset({"ok", "OFF", "CUT", "CLOSED", "STOPPED"})

# names that are LAN names by construction (and the TLDs reserved never to resolve publicly)
REFUSED_SUFFIXES = ("local", "localhost", "localdomain", "internal", "intranet", "lan", "home", "corp",
                    "private", "home.arpa", "arpa", "onion", "invalid", "test", "example", "alt")
# address ranges the CA may never certify, and the proxy never connects to (IPv6 is not served at all in M42)
CA_EXCLUDED_NETS = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
                    "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4",
                    "240.0.0.0/4", "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8", "::ffff:0:0/96",
                    "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16")
NAT64_NETS = tuple(ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48"))


class Refuse(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


class Closed(Exception):
    """The other side closed before a whole request or answer arrived."""


class SetupError(Exception):
    pass


# ----------------------------------------------------------------------
# Addresses and names (the M9 rules of aether/network/firewall.py, ported and tightened)
# ----------------------------------------------------------------------

def is_public(address: str) -> bool:
    """Globally routable and not multicast. IPv4-mapped IPv6 is judged as IPv4; 6to4, Teredo and NAT64
    (which can carry a private IPv4 address inside) are refused."""
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None or ip.teredo is not None:
            return False
        elif any(ip in net for net in NAT64_NETS):
            return False
    return ip.is_global and not ip.is_multicast


def local_addresses() -> frozenset:
    """This machine's own addresses (Linux /proc, then the host name): never a destination, even if global."""
    found: set[str] = set()
    try:
        last = None
        for line in Path("/proc/net/fib_trie").read_text().splitlines():
            text = line.strip()
            if text.startswith("|-- "):
                last = text[4:]
            elif text.startswith("/32 host LOCAL") and last:
                found.add(last)
    except OSError:
        pass
    try:
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            found.add(str(ipaddress.IPv6Address(bytes.fromhex(line.split()[0]))))
    except (OSError, ValueError, IndexError):
        pass
    try:
        found.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    return frozenset(found)


_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_TLD = re.compile(r"(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})\Z")


def check_host(host: str, refused: tuple = ()) -> str:
    """The name, lowercased and without a trailing dot, or Refuse("HOST_SYNTAX"). Checked before any lookup:
    lowercase LDH labels (the guest sends punycode), at least two labels, an alphabetic TLD (so no IP literal
    in any spelling: 127.1, 0x7f.1, [::1], 2130706433), and no LAN suffix. The name later becomes an openssl
    argument, so this is deliberately strict."""
    if not isinstance(host, str) or not host.isascii():
        raise Refuse("HOST_SYNTAX", "the host name must be ASCII (punycode)")
    name = host.lower()
    if name.endswith("."):
        name = name[:-1]
    if not name or len(name) > 253:
        raise Refuse("HOST_SYNTAX", "empty or too long host name")
    labels = name.split(".")
    if len(labels) < 2:
        raise Refuse("HOST_SYNTAX", f"{name!r} is a single-label (LAN) name")
    if not all(_LABEL.match(label) for label in labels):
        raise Refuse("HOST_SYNTAX", f"{name!r} is not a valid host name")
    if not _TLD.match(labels[-1]):
        raise Refuse("HOST_SYNTAX", f"{name!r}: IP literals are not served, only names")
    for suffix in REFUSED_SUFFIXES + tuple(refused):
        if suffix and (name == suffix or name.endswith("." + suffix)):
            raise Refuse("HOST_SYNTAX", f"{name!r} is a local name")
    return name


def system_resolve(host: str) -> list:
    """One lookup, IPv4 only, as an FQDN: the trailing dot stops resolv.conf's search suffix (the router's .lan)
    from being tried after an NXDOMAIN."""
    try:
        infos = socket.getaddrinfo(host + ".", 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise Refuse("DNS_FAILED", f"cannot resolve {host}: {exc}") from None
    return list(dict.fromkeys(info[4][0] for info in infos))


# ----------------------------------------------------------------------
# The household's own public address: what an echo service may answer, and how a service is named
# ----------------------------------------------------------------------

OWN_AGREE = 2              # services that must give the same address in one round (a constant, not a config key)
OWN_ROUND_SECONDS = 20.0   # one service's whole budget: a cold lookup through the router can stall 5-10 s
OWN_RETRY = 15.0           # after a failed round: 15 s, 30 s, 60 s ... up to own_address_refresh
OWN_ANSWER_MAX = 64        # bytes of body an answer may have
OWN_KEEP_MAX = 64          # addresses kept denied at most (the newest; the current ones always)
OWN_SERVICES_MAX = 8
OWN_SERVICES_MIN = 3       # what the service demands: two must agree, one may be down
OWN_CLOCK_SLACK = 120.0    # a clock set back further than this makes the agreement stale, not fresh
OWN_USER_AGENT = "netproxy-own-address/1"   # the proxy's own requests name neither the project nor a contact
_DOTTED_QUAD = re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}\Z")
_OWN_SERVICE = re.compile(r"https://([a-z0-9.-]{1,253})(/[!$&'()*+,\-./0-9:;=@A-Z_a-z~]{0,200})\Z")


def parse_own_answer(body: bytes) -> ipaddress.IPv4Address:
    """The address an IP-echo service answered, or Refuse("OWN_ANSWER"). The whole body must be one dotted quad
    (white space around it aside) that is a public address: never a search inside a page, never IPv6, no
    leading zeros. The messages here never repeat the body."""
    try:
        text = body.decode("ascii").strip()
    except UnicodeDecodeError:
        raise Refuse("OWN_ANSWER", "the answer is not a bare IPv4 address") from None
    if not _DOTTED_QUAD.match(text):
        raise Refuse("OWN_ANSWER", "the answer is not a bare IPv4 address")
    try:
        ip = ipaddress.IPv4Address(text)
    except ValueError:
        raise Refuse("OWN_ANSWER", "the answer is not a bare IPv4 address") from None
    if str(ip) != text or not is_public(text):
        raise Refuse("OWN_ANSWER", "the answer is not a public IPv4 address")
    return ip


def own_service(url) -> tuple:
    """(host, path) of an ``own_address_services`` entry: https, port 443, a name check_host accepts, a plain
    path without a query."""
    match = _OWN_SERVICE.match(url) if isinstance(url, str) else None
    if not match:
        raise SetupError(f"own_address_services: {url!r} is not https://<name>/<path> (no port, no query)")
    try:
        host = check_host(match.group(1))
    except Refuse as exc:
        raise SetupError(f"own_address_services: {exc}") from None
    if host != match.group(1):
        raise SetupError(f"own_address_services: write {url!r} in lower case, without a trailing dot")
    return host, match.group(2)


# ----------------------------------------------------------------------
# HTTP/1.1 heads, read strictly
# ----------------------------------------------------------------------

_TOKEN = re.compile(rb"[!#$%&'*+\-.^_`|~0-9A-Za-z]+\Z")
_METHOD = re.compile(rb"[A-Z]{1,20}\Z")
_TARGET = re.compile(rb"[\x21\x22\x24-\x7e]+\Z")   # visible ASCII except '#': no spaces, controls or fragments
_BARE_LF = re.compile(rb"(?<!\r)\n")
_BARE_CR = re.compile(rb"\r(?!\n)")
_PRINTABLE = re.compile(r"[\x20-\x7e]{0,256}\Z")
_PRINTABLE_LONG = re.compile(r"[\x20-\x7e]{0,8192}\Z")  # 12-20: a browser site's headers (cookies run long)
_STATUS_LINE = re.compile(rb"HTTP/1\.[01] ([1-9][0-9]{2})(?: ([\x09\x20-\x7e]*))?.*\Z", re.S)


def read_head(sock, limit: int, deadline: float, initial: bytes = b"", strict: bool = True):
    """Read up to the end of a head (CRLF CRLF). Returns (head, bytes read past it)."""
    buf = bytearray(initial)
    while True:
        end = buf.find(b"\r\n\r\n")
        if end >= 0:
            head, rest = bytes(buf[:end + 4]), bytes(buf[end + 4:])
            if strict and (_BARE_LF.search(head) or _BARE_CR.search(head[:-4])):
                raise Refuse("BAD_REQUEST", "lines must end in CRLF")
            if end + 4 > limit:
                raise Refuse("BAD_REQUEST", "head too large")
            return head, rest
        if strict and _BARE_LF.search(buf):
            raise Refuse("BAD_REQUEST", "lines must end in CRLF")
        if len(buf) > limit:
            raise Refuse("BAD_REQUEST", "head too large")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Refuse("TIMEOUT", "the head did not arrive in time")
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(16384)
        except socket.timeout:
            raise Refuse("TIMEOUT", "the head did not arrive in time") from None
        if not chunk:
            raise Closed()
        buf += chunk


def read_exact(sock, length: int, initial: bytes, deadline: float) -> bytes:
    data = bytearray(initial[:length])
    while len(data) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Refuse("TIMEOUT", "the body did not arrive in time")
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(min(65536, length - len(data)))
        except socket.timeout:
            raise Refuse("TIMEOUT", "the body did not arrive in time") from None
        if not chunk:
            raise Closed()
        data += chunk
    return bytes(data)


def parse_head(head: bytes, max_headers: int = 64):
    """(method, target, [(lowercase name, value)]) of a strict HTTP/1.1 request head, or Refuse("BAD_REQUEST").
    12-14 (security review): CRLF only, no obs-fold, no whitespace before a colon, no duplicate Host,
    Content-Length or Transfer-Encoding, no control or non-ASCII bytes, no spaces or '#' in the target."""
    lines = head[:-4].split(b"\r\n")
    parts = lines[0].split(b" ")
    if len(parts) != 3:
        raise Refuse("BAD_REQUEST", "malformed request line")
    method, target, version = parts
    if not _METHOD.match(method):
        raise Refuse("BAD_REQUEST", "malformed method")
    if version != b"HTTP/1.1":
        raise Refuse("BAD_REQUEST", "only HTTP/1.1 is spoken here")
    if not _TARGET.match(target):
        raise Refuse("BAD_REQUEST", "the request target has spaces, control characters or '#'")
    headers = []
    for line in lines[1:]:
        if not line or line[:1] in (b" ", b"\t"):
            raise Refuse("BAD_REQUEST", "folded or empty header line")
        name, sep, value = line.partition(b":")
        if not sep or not _TOKEN.match(name):
            raise Refuse("BAD_REQUEST", "malformed header name")
        value = value.strip(b" \t")
        if any((c < 0x20 and c != 0x09) or c >= 0x7f for c in value):
            raise Refuse("BAD_REQUEST", "control or non-ASCII bytes in a header")
        headers.append((name.decode("ascii").lower(), value.decode("ascii")))
    if len(headers) > max_headers:
        raise Refuse("BAD_REQUEST", "too many headers")
    names = [name for name, _ in headers]
    for single in ("host", "content-length", "transfer-encoding"):
        if names.count(single) > 1:
            raise Refuse("BAD_REQUEST", f"duplicate {single} header")
    return method.decode("ascii"), target.decode("ascii"), headers


def first(headers, name: str):
    for key, value in headers:
        if key == name:
            return value
    return None


# outbound: rebuilt from these only (no Cookie, Authorization, Referer, Origin, X-*, ...)
FORWARD = (("accept", "Accept"), ("accept-language", "Accept-Language"), ("accept-encoding", "Accept-Encoding"),
           ("range", "Range"), ("if-none-match", "If-None-Match"), ("if-modified-since", "If-Modified-Since"))
# 12-20: on a browser site, the guest's headers go out except these (hop-by-hop, framing, the proxy's own)
DROP_REQUEST = frozenset({"host", "content-length", "connection", "proxy-connection", "keep-alive",
                          "transfer-encoding", "te", "trailer", "upgrade", "http2-settings", "expect",
                          "proxy-authorization", "proxy-authenticate"})
BROWSER_SITE_KEYS = {"name": str, "suffixes": list, "host_rate": (int, float), "host_burst": int, "host_per_day": int,
                     "requests_per_minute": int, "requests_per_day": int, "spike_requests_10s": int, "max_body": int,
                     "daily_bytes_out": int}
BROWSER_SITE_MAX = {"host_rate": 50, "host_burst": 200, "host_per_day": 50000, "requests_per_minute": 1000,
                    "requests_per_day": 50000, "spike_requests_10s": 500, "max_body": 1024 * 1024,
                    "daily_bytes_out": 256 * 1024 * 1024}
# inbound: dropped
DROP_RESPONSE = frozenset({"set-cookie", "set-cookie2", "alt-svc", "connection", "keep-alive", "proxy-connection",
                           "proxy-authenticate", "upgrade"})


def parse_response_head(head: bytes, cookies: bool = False):
    """(status, the head to send to the guest, content length or None). Cookies (but on a browser site, 12-20)
    and hop-by-hop headers dropped."""
    lines = head[:-4].split(b"\r\n")
    match = _STATUS_LINE.match(lines[0])
    if not match:
        raise Refuse("UPSTREAM_PROTOCOL", "malformed status line")
    status = int(match.group(1))
    reason = (match.group(2) or b"").decode("ascii", "replace")[:80]
    kept, lengths, chunked = [], set(), False
    for line in lines[1:]:
        name, sep, value = line.partition(b":")
        if not sep or not _TOKEN.match(name):
            continue
        key = name.decode("ascii").lower()
        value = value.strip(b" \t")
        if (key in DROP_RESPONSE and not (cookies and key == "set-cookie")) or any((c < 0x20 and c != 0x09) or c == 0x7f for c in value):
            continue
        if key == "content-length":
            if not value.isdigit() or len(value) > 15:
                raise Refuse("UPSTREAM_PROTOCOL", "bad Content-Length")
            lengths.add(int(value))
        if key == "transfer-encoding":
            chunked = True
        kept.append((key, name + b": " + value))
    if len(lengths) > 1:
        raise Refuse("UPSTREAM_PROTOCOL", "conflicting Content-Length")
    if chunked:
        kept = [(key, line) for key, line in kept if key != "content-length"]
    length = None if chunked or not lengths else lengths.pop()
    out = b"\r\n".join([f"HTTP/1.1 {status} {reason}".rstrip().encode("ascii")] + [line for _, line in kept]
                       + [b"Connection: close", b"", b""])
    return status, out, length


class ChunkedEnd:
    """12-20 (M54 trial): where a chunked body ends, read from the bytes as they pass (they are sent on unchanged).
    A server may keep the connection open after the last chunk although asked to close (googlevideo.com does):
    waiting for it to close held every video segment 30 s, until the idle timeout. ``feed`` gives how many of
    the bytes belong to the body once its end is seen, else None; malformed framing raises Refuse."""

    def __init__(self):
        self.state, self.line, self.left = "size", b"", 0

    def feed(self, data: bytes):
        i = 0
        while i < len(data):
            if self.state == "data":
                take = min(self.left, len(data) - i)
                i += take
                self.left -= take
                if self.left == 0:
                    self.state = "crlf"
                continue
            end = data.find(b"\n", i)
            if end < 0:
                self.line += data[i:]
                if len(self.line) > 4096:
                    raise Refuse("UPSTREAM_PROTOCOL", "a chunk line is too long")
                return None
            line, self.line = (self.line + data[i:end]).rstrip(b"\r"), b""
            i = end + 1
            if self.state == "crlf":
                if line:
                    raise Refuse("UPSTREAM_PROTOCOL", "no CRLF after a chunk")
                self.state = "size"
            elif self.state == "size":
                size = line.split(b";", 1)[0].strip()
                if not size or len(size) > 15 or any(c not in b"0123456789abcdefABCDEF" for c in size):
                    raise Refuse("UPSTREAM_PROTOCOL", "a malformed chunk size")
                self.left = int(size, 16)
                self.state = "data" if self.left else "trailer"
            elif not line:   # trailer: an empty line ends the body
                return i
        return None


def refusal(code: str, message: str) -> bytes:
    status = HTTP_STATUS.get(code, 403)
    text = "".join(ch if " " <= ch <= "~" else "?" for ch in message)[:200]
    body = f"aether-netproxy: {code}: {text}\n".encode("ascii")
    return (f"HTTP/1.1 {status} {REASONS.get(status, 'Refused')}\r\nContent-Type: text/plain\r\n"
            f"X-Aether-Net: {code}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode("ascii") + body


# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------

def make_config(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise SetupError("the config must be a JSON object")
    unknown = sorted(set(raw) - set(DEFAULTS))
    if unknown:
        raise SetupError(f"unknown config keys: {unknown}")
    config = dict(DEFAULTS)
    config.update(raw)
    for key, default in DEFAULTS.items():
        value = config[key]
        if isinstance(default, bool) or isinstance(value, bool):
            raise SetupError(f"{key}: booleans are not used")
        if isinstance(default, (int, float)):
            if not isinstance(value, (int, float)) or value < 0:
                raise SetupError(f"{key}: a number >= 0 is needed")
            if isinstance(default, int) and not isinstance(value, int):
                raise SetupError(f"{key}: a whole number is needed")
        elif not isinstance(value, type(default)):
            raise SetupError(f"{key}: a {type(default).__name__} is needed")
    if config["version"] != 1:
        raise SetupError("version must be 1")
    if not 1 <= config["listen_port"] <= 65535:
        raise SetupError("listen_port out of range")
    ranges = config["allowed_cids"]
    if not ranges or not all(isinstance(r, list) and len(r) == 2 and all(isinstance(c, int) and not
                             isinstance(c, bool) for c in r) and 3 <= r[0] <= r[1] < 0xFFFFFFFF for r in ranges):
        raise SetupError("allowed_cids: a list of [first, last] CIDs, each >= 3")
    for entry in config["deny_addresses"]:
        try:
            ipaddress.ip_network(entry, strict=False)
        except (TypeError, ValueError):
            raise SetupError(f"deny_addresses: {entry!r} is not an address or network") from None
    services = [own_service(url) for url in config["own_address_services"]]
    if len(services) > OWN_SERVICES_MAX:
        raise SetupError(f"own_address_services: at most {OWN_SERVICES_MAX}")
    names = [host for host, _ in services]
    for i, a in enumerate(names):   # one operator must not count as two voices
        if any(a == b or a.endswith("." + b) or b.endswith("." + a) for b in names[i + 1:]):
            raise SetupError(f"own_address_services: {a} is there twice (or under another entry's name)")
    # bounds, so that no value can switch the check off quietly (an agreement that never goes stale, an address
    # forgotten at once)
    if not 60 <= config["own_address_refresh"] <= 1800:
        raise SetupError("own_address_refresh: between 60 and 1800 seconds")
    if not 2 * config["own_address_refresh"] <= config["own_address_max_age"] <= 6 * 3600:
        raise SetupError("own_address_max_age: at least two refreshes, at most 6 hours")
    if not 1 <= config["own_address_keep_days"] <= 3650:
        raise SetupError("own_address_keep_days: between 1 and 3650")
    for entry in config["post_allow"]:
        if not isinstance(entry, dict) or set(entry) != {"host", "path", "max_body"}:
            raise SetupError("post_allow: entries are {host, path, max_body}")
        try:
            check_host(entry["host"])
        except Refuse as exc:
            raise SetupError(f"post_allow: {exc}") from None
        if not isinstance(entry["path"], str) or not entry["path"].startswith("/") \
                or not _TARGET.match(entry["path"].encode("ascii", "replace")):
            raise SetupError("post_allow: path must start with /")
        if _odd_post_path(entry["path"]) or "?" in entry["path"]:
            raise SetupError("post_allow: no dot segments, no %2e/%2f/%5c, no backslash, no query in the path")
        if not isinstance(entry["max_body"], int) or not 0 <= entry["max_body"] <= MB:
            raise SetupError("post_allow: max_body is at most 1 MB")
    names = set()
    for site in config["browser_sites"]:
        if not isinstance(site, dict) or set(site) != set(BROWSER_SITE_KEYS):
            raise SetupError(f"browser_sites: entries have exactly {sorted(BROWSER_SITE_KEYS)}")
        for key, kind in BROWSER_SITE_KEYS.items():
            if isinstance(site[key], bool) or not isinstance(site[key], kind):
                raise SetupError(f"browser_sites: {key} has the wrong type")
            if key in BROWSER_SITE_MAX and not 0 < site[key] <= BROWSER_SITE_MAX[key]:
                raise SetupError(f"browser_sites: {key} is above 0 and at most {BROWSER_SITE_MAX[key]}")
        if not site["name"] or not _PRINTABLE.match(site["name"]) or site["name"] in names:
            raise SetupError("browser_sites: each needs its own printable name")
        names.add(site["name"])
        if not site["suffixes"]:
            raise SetupError("browser_sites: suffixes may not be empty")
        for suffix in site["suffixes"]:
            if not isinstance(suffix, str) or suffix.count(".") < 1:
                raise SetupError("browser_sites: a suffix is a name with a dot (youtube.com, not com)")
            try:
                check_host(suffix)
            except Refuse as exc:
                raise SetupError(f"browser_sites: {exc}") from None
    for key in ("state_dir", "log_dir", "flag_dir", "root_flag", "browser_off_flag", "openssl"):
        if not os.path.isabs(config[key]):
            raise SetupError(f"{key} must be an absolute path")
    if not _PRINTABLE.match(config["user_agent"]):
        raise SetupError("user_agent must be printable ASCII")
    return config


def load_config(path) -> dict:
    try:
        with open(path, "rb") as handle:
            raw = json.load(handle)
    except (OSError, ValueError) as exc:
        raise SetupError(f"cannot read the config {path}: {exc}") from None
    return make_config(raw)


def check_install(script: Path, config_path: Path) -> None:
    """Like aether-vmctl: never root, and nothing it trusts writable by the user it runs as."""
    if os.geteuid() == 0:
        raise SetupError("aether-netproxy never runs as root")
    for path in (script, script.parent, config_path, config_path.parent):
        if os.access(path, os.W_OK):
            raise SetupError(f"{path} can be written by this user; it must belong to root")


def check_test_config(config: dict, config_path: Path, max_seconds) -> None:
    """12-14 (reviews): the pre-root live test runs as ych, without the service's kernel guards. Keep it apart
    from the service and short: never port 3128 or the service's paths, single CIDs only, a hard time limit."""
    if config["listen_port"] == SERVICE_PORT:
        raise SetupError(f"--test never listens on the service's port {SERVICE_PORT}")
    if config_path.resolve() == DEFAULT_CONFIG:
        raise SetupError("--test never uses the service's config")
    for key, default in (("state_dir", DEFAULT_STATE_DIR), ("log_dir", DEFAULT_LOG_DIR)):
        paths = {Path(os.path.abspath(config[key])), Path(config[key]).resolve()}
        bases = {Path(default), Path(default).resolve()}
        if any(path == base or base in path.parents for path in paths for base in bases):
            raise SetupError(f"--test never uses {default}")
    if len(config["allowed_cids"]) > 2 or any(a != b for a, b in config["allowed_cids"]):
        raise SetupError("--test serves single CIDs only (the test VM's)")
    if max_seconds is None or not 0 < max_seconds <= 3600:
        raise SetupError("--test needs --max-seconds (at most 3600)")


def atomic_write(path: Path, data: bytes, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        os.fchmod(fd, mode)
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


# ----------------------------------------------------------------------
# The CA and the per-host certificates (openssl CLI: the ssl module cannot mint)
# ----------------------------------------------------------------------

def _openssl(binary: str, args: list, conf: Path) -> None:
    env = {"PATH": "/usr/bin:/bin", "OPENSSL_CONF": str(conf)}
    try:
        done = subprocess.run([binary, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refuse("MINT", f"openssl did not run: {exc}") from None
    if done.returncode != 0:
        raise Refuse("MINT", f"openssl {args[0]} failed: {done.stderr.decode('ascii', 'replace')[-300:]}")


BACKDATE = 3600   # seconds: a guest clock a little behind the G16's must not see a fresh certificate as "not yet valid"
_NOT_BEFORE: dict = {}


def validity_args(binary: str, days: int) -> list:
    """``-not_before`` an hour back and ``-not_after`` ``days`` ahead where the openssl CLI has them (OpenSSL 3.4+,
    the G16's 3.5); else ``-days`` alone (LibreSSL, older OpenSSL: the certificate starts now). 12-14 (live test):
    the freshly booted guest's clock was 1.4 s behind the G16's, and every certificate minted at its first
    CONNECT was refused as "not yet valid"."""
    if binary not in _NOT_BEFORE:
        try:
            done = subprocess.run([binary, "x509", "-help"], stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=30, env={"PATH": "/usr/bin:/bin"})
            _NOT_BEFORE[binary] = b"-not_before" in done.stdout + done.stderr
        except (OSError, subprocess.SubprocessError):
            _NOT_BEFORE[binary] = False
    if not _NOT_BEFORE[binary]:
        return ["-days", str(days)]
    now = time.time()
    stamp = lambda t: time.strftime("%Y%m%d%H%M%SZ", time.gmtime(t))   # noqa: E731
    return ["-not_before", stamp(now - BACKDATE), "-not_after", stamp(now + days * 86400)]


def _mask(net: str) -> str:
    network = ipaddress.ip_network(net)
    return f"{network.network_address}/{network.netmask}"


def ca_config(hostnames=()) -> str:
    """basicConstraints pathlen:0, and name constraints excluding the private ranges and LAN names: even with
    the key, no certificate for a LAN host would be trusted by the guest."""
    excluded = [f"excluded;IP.{i} = {_mask(net)}" for i, net in enumerate(CA_EXCLUDED_NETS)]
    names = list(dict.fromkeys(list(REFUSED_SUFFIXES) + [h.lower() for h in hostnames if _hostname_ok(h)]))
    excluded += [f"excluded;DNS.{i} = {name}" for i, name in enumerate(names)]
    return ("[req]\ndistinguished_name = dn\nprompt = no\n[dn]\n"
            f"CN = {CA_NAME}\n[v3_ca]\nbasicConstraints = critical,CA:TRUE,pathlen:0\n"
            "keyUsage = critical,keyCertSign,cRLSign\nsubjectKeyIdentifier = hash\n"
            "nameConstraints = critical,@nc\n[nc]\n" + "\n".join(excluded) + "\n")


def _hostname_ok(name: str) -> bool:
    return bool(name) and all(_LABEL.match(label) for label in name.lower().split("."))


REQ_CONFIG = "[req]\ndistinguished_name = dn\n[dn]\n"
LONG_HOST_CN = "aether-netproxy leaf"   # the subject of a leaf whose host is longer than a CN may be


def fingerprint(cert_path: Path) -> str:
    der = ssl.PEM_cert_to_DER_cert(cert_path.read_text())
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


class CertStore:
    """state_dir/ca/ca.crt (0644), ca/private/{ca,leaf}.key (0600 in a 0700 folder), certs/<host>.pem (cache)."""

    def __init__(self, state_dir, openssl: str, days: int = 30, renew_days: int = 7, cache_max: int = 5000,
                 mint_rate: float = 2.0):
        self.dir = Path(state_dir)
        self.ca_dir = self.dir / "ca"
        self.private = self.ca_dir / "private"
        self.certs = self.dir / "certs"
        self.ca_crt = self.ca_dir / "ca.crt"
        self.ca_key = self.private / "ca.key"
        self.leaf_key = self.private / "leaf.key"
        self.openssl = openssl
        self.days, self.renew_days, self.cache_max, self.mint_rate = days, renew_days, cache_max, mint_rate
        self.lock = threading.Lock()
        self.host_locks: dict = {}
        self.contexts: OrderedDict = OrderedDict()
        self.mint_tokens = [max(1.0, mint_rate * 2), time.monotonic()]
        self._sha = None

    # -- set up --------------------------------------------------------
    def _dirs(self) -> None:
        old = os.umask(0o022)
        try:
            self.ca_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
            self.private.mkdir(mode=0o700, exist_ok=True)
            self.certs.mkdir(mode=0o700, exist_ok=True)
        finally:
            os.umask(old)
        for folder in (self.private, self.certs):
            info = os.lstat(folder)
            if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
                raise SetupError(f"{folder} must be a folder of this user with mode 0700")

    def _new_key(self, path: Path) -> None:
        with tempfile.TemporaryDirectory(dir=self.private) as tmp:
            conf = Path(tmp) / "req.cnf"
            conf.write_text(REQ_CONFIG)
            out = Path(tmp) / "key.pem"
            old = os.umask(0o077)
            try:
                _openssl(self.openssl, ["ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(out)], conf)
            finally:
                os.umask(old)
            os.chmod(out, 0o600)
            os.replace(out, path)

    def init_ca(self, new: bool = False, hostnames=()) -> str:
        self._dirs()
        have = self.ca_crt.exists(), self.ca_key.exists()
        if all(have) and not new:
            self._leaf_key()
            return fingerprint(self.ca_crt)
        if any(have) and not new:
            raise SetupError("the CA is incomplete; run init-ca --new (and rebuild golden-net)")
        self._new_key(self.ca_key)
        with tempfile.TemporaryDirectory(dir=self.private) as tmp:
            conf = Path(tmp) / "ca.cnf"
            conf.write_text(ca_config(hostnames))
            out = Path(tmp) / "ca.crt"
            _openssl(self.openssl, ["req", "-x509", "-new", "-key", str(self.ca_key), "-sha256",
                                    *validity_args(self.openssl, 730),
                                    "-config", str(conf), "-extensions", "v3_ca", "-out", str(out)], conf)
            os.chmod(out, 0o644)
            os.replace(out, self.ca_crt)
        if new:
            for old in self.certs.glob("*.pem"):
                old.unlink(missing_ok=True)
            self.leaf_key.unlink(missing_ok=True)
            with self.lock:
                self.contexts.clear()
        self._leaf_key()
        self._sha = None
        return fingerprint(self.ca_crt)

    def _leaf_key(self) -> None:
        if not self.leaf_key.exists():
            self._new_key(self.leaf_key)

    def check(self) -> None:
        self._dirs()
        for path in (self.ca_crt, self.ca_key):
            if not path.exists():
                raise SetupError(f"{path} is missing: run init-ca first")
        if os.lstat(self.ca_key).st_mode & 0o077:
            raise SetupError(f"{self.ca_key} must be mode 0600")
        self._leaf_key()

    def ca_sha256(self):
        if self._sha is None:
            try:
                self._sha = fingerprint(self.ca_crt).replace(":", "").lower()
            except (OSError, ValueError):
                return None
        return self._sha

    # -- per-host certificates ----------------------------------------
    def path(self, host: str) -> Path:
        return self.certs / f"{host}.pem"

    def valid_until(self, path: Path):
        try:
            minted = path.stat().st_mtime
        except FileNotFoundError:
            return None
        return minted + (self.days - self.renew_days) * 86400

    def context(self, host: str) -> ssl.SSLContext:
        """A server context for exactly this host (the CONNECT host is known before the handshake); its SNI
        callback refuses any other name, and a missing one."""
        now = time.time()
        with self.lock:
            cached = self.contexts.get(host)
            if cached and cached[1] > now:
                self.contexts.move_to_end(host)
                return cached[0]
            host_lock = self.host_locks.setdefault(host, threading.Lock())
            if len(self.host_locks) > 10000:
                self.host_locks = {host: host_lock}
        with host_lock:
            path = self.path(host)
            until = self.valid_until(path)
            if until is None or until <= now:
                self._take_mint_token()
                self.mint(host, path)
                self.prune()
                until = self.valid_until(path)
            context = self._server_context(host, path)
        with self.lock:
            self.contexts[host] = (context, until)
            while len(self.contexts) > 256:
                self.contexts.popitem(last=False)
        return context

    def _take_mint_token(self) -> None:
        with self.lock:
            tokens, last = self.mint_tokens
            now = time.monotonic()
            tokens = min(max(1.0, self.mint_rate * 2), tokens + max(0.0, now - last) * self.mint_rate)
            if tokens < 1:
                self.mint_tokens = [tokens, now]
                raise Refuse("RATE", "too many new hosts at once (certificate minting)")
            self.mint_tokens = [tokens - 1, now]

    def mint(self, host: str, path: Path) -> None:
        """Two openssl steps that work with OpenSSL 3 and LibreSSL alike; argv lists, never a shell, and the host
        has passed check_host (LDH labels only). The key identifiers are required: Python 3.13+ (the guest's)
        verifies with VERIFY_X509_STRICT, which refuses a leaf without an Authority Key Identifier."""
        if not _hostname_ok(host):
            raise Refuse("HOST_SYNTAX", "not a host name")
        with tempfile.TemporaryDirectory(dir=self.certs) as tmp:
            conf, csr, ext, out = (Path(tmp) / n for n in ("req.cnf", "leaf.csr", "ext.cnf", "leaf.pem"))
            conf.write_text(REQ_CONFIG)
            ext.write_text("[leaf]\nbasicConstraints = critical,CA:FALSE\nkeyUsage = critical,digitalSignature\n"
                           f"extendedKeyUsage = serverAuth\nsubjectAltName = DNS:{host}\n"
                           "subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid:always\n")
            # 12-14 (review): a CN holds at most 64 characters (openssl refuses more); the SAN, which is what
            # clients check, always carries the full name
            cn = host if len(host) <= 64 else LONG_HOST_CN
            _openssl(self.openssl, ["req", "-new", "-key", str(self.leaf_key), "-subj", f"/CN={cn}",
                                    "-config", str(conf), "-out", str(csr)], conf)
            _openssl(self.openssl, ["x509", "-req", "-in", str(csr), "-CA", str(self.ca_crt), "-CAkey",
                                    str(self.ca_key), "-set_serial", str(secrets.randbits(127) | 1),
                                    *validity_args(self.openssl, self.days), "-sha256", "-extfile", str(ext),
                                    "-extensions", "leaf",
                                    "-out", str(out)], conf)
            os.chmod(out, 0o644)
            os.replace(out, path)

    def prune(self) -> None:
        files = sorted(self.certs.glob("*.pem"), key=lambda p: p.stat().st_mtime)
        for old in files[:max(0, len(files) - self.cache_max)]:
            old.unlink(missing_ok=True)
            with self.lock:
                self.contexts.pop(old.name[:-4], None)

    def _server_context(self, host: str, path: Path) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(path), str(self.leaf_key))
        context.set_alpn_protocols(["http/1.1"])

        def check_sni(sock, name, _context, expected=host):
            try:
                sock.aether_sni = name
            except AttributeError:
                pass
            if name is None or name.lower().rstrip(".") != expected:
                return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
            return None

        context.sni_callback = check_sni
        return context


def default_upstream_context() -> ssl.SSLContext:
    context = ssl.create_default_context()   # the system store, check_hostname, CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # No ALPN upstream (12-15, live): with Python's TLS hello plus ALPN "http/1.1", Wikimedia answers every
    # request 403 ("Please respect our robot policy"); the same hello without ALPN gets 200, as do curl and the
    # Mac. Without ALPN a server cannot pick h2, so the reply is HTTP/1.1 all the same. The guest-facing side
    # (_server_context) keeps ALPN http/1.1 only.
    return context


# ----------------------------------------------------------------------
# The household's own public address, learned (12-14: the address is dynamic, so nobody can keep a list right)
# ----------------------------------------------------------------------

class OwnAddress:
    """What the household's public IPv4 address is right now, and every address it was while this proxy ran.

    A round asks every service of ``own_address_services`` at once (Proxy.own_fetch: the proxy's normal upstream
    path, with nothing of the guest's in it). An address that at least OWN_AGREE services gave in the same round
    is learned: ``denies`` is true for it from then on (OWN_ADDRESS), for ``own_address_keep_days``. A liar
    alone learns nothing; two that agree on a wrong address can add one more address to deny, or close the
    proxy, but never hide the right one: it is learned whenever two honest services answer, and a service that
    is not asked because its name resolves to a learned address makes the round count as no agreement.

    It fails closed: ``problem`` names why nothing may be served, "own_address_unknown" until the first
    agreement and "own_address_stale" once the last one is older than ``own_address_max_age`` (or the clock went
    back), once no round at all was finished for two refreshes (the network was off, the machine slept), once a
    round without an agreement brought an answer that is no address it knows (the address may have changed:
    ``doubt``), and once a service could not be asked because its name resolves to a learned address
    (``blind``). The last two last until the next round with an agreement in which every service was asked.
    While a switch is off or a cut holds, nothing is asked (off means that nothing leaves); the next round comes
    at once when the network is on again.

    The addresses live in this object only. They are never logged, never in the status or the state file and
    never on stderr; a restart learns again before it serves anything (docs/m42.md §11)."""

    def __init__(self, proxy):
        self.proxy = proxy
        config = proxy.config
        self.services = [own_service(url) for url in config["own_address_services"]]
        self.refresh_every = float(config["own_address_refresh"])
        self.max_age = float(config["own_address_max_age"])
        self.keep = config["own_address_keep_days"] * 86400.0
        self.pace = min(1.0, max(0.05, float(config["tick"])))
        self.lock = threading.Lock()
        self.round_lock = threading.Lock()
        self.kept: dict = {}             # IPv4Address -> when a round last agreed on it
        self.current: frozenset = frozenset()
        self.doubt: dict = {}            # IPv4Address -> when: answers no round agreed on, while none agreed
        self.blind = 0                   # services the last round could not ask (OWN_ADDRESS on their own name)
        self.agreed_at = None            # the last round with an agreement
        self.checked_at = None           # the last round
        self.agreed = self.answered = self.asked = 0
        self.failures = 0                # rounds without an agreement since the last one with
        self.rounds = 0
        self.changes = 0
        self.changed_at = None
        self.busy: set = set()           # services whose last request has not come back yet
        self.was = "own_address_unknown"
        self.stopped = threading.Event()
        self.thread = None

    # -- what the proxy asks ------------------------------------------
    def reserved(self, host: str) -> bool:
        """The echo services (and names under them) are the proxy's own: a guest cannot use them up."""
        return any(host == name or host.endswith("." + name) for name, _ in self.services)

    def denies(self, ip) -> bool:
        with self.lock:
            return ip in self.kept

    def texts(self) -> list:
        """The learned addresses (and the doubted ones, which may be the new address) as text, for Proxy.log
        to blank them out of what a guest sent, and for Proxy._not_own_text."""
        with self.lock:
            return [str(ip) for ip in self.kept] + [str(ip) for ip in self.doubt if ip not in self.kept]

    def problem(self):
        now = self.proxy.clock()
        with self.lock:
            if self.agreed_at is None:
                return "own_address_unknown"
            age = now - self.agreed_at
            if age > self.max_age or age < -OWN_CLOCK_SLACK:
                return "own_address_stale"
            # 12-14 (review): no round finished for two refreshes (off, cut, sleep, a stuck thread): what is
            # known may be old, so the first rounds after it come before anything is served
            if now - self.checked_at > 2 * self.refresh_every + OWN_ROUND_SECONDS + 2:
                return "own_address_stale"
            if self.doubt or self.blind:
                return "own_address_stale"
        return None

    def status(self) -> dict:
        """For status.json: times and counts only, never an address or anything made from one."""
        problem = self.problem()
        with self.lock:
            return {"state": {None: "known", "own_address_unknown": "unknown"}.get(problem, "stale"),
                    "learned": _rounded(self.agreed_at), "checked": _rounded(self.checked_at),
                    "agreed": self.agreed, "answered": self.answered, "asked": self.asked,
                    "failures": self.failures, "kept": len(self.kept), "changes": self.changes,
                    "changed": _rounded(self.changed_at), "doubted": len(self.doubt), "blind": self.blind}

    # -- life ----------------------------------------------------------
    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, daemon=True, name="netproxy-own-address")
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread is not None:
            self.thread.join(timeout=3)

    def _loop(self) -> None:
        while True:
            try:
                self.poll()
            except Exception as exc:   # the type only: nothing an answer carried may reach stderr
                sys.stderr.write(f"aether-netproxy: own address: {type(exc).__name__}\n")
            if self.stopped.wait(self.pace):
                return

    def poll(self) -> None:
        """One step of the learner's loop: note a lost agreement, and ask again when it is time."""
        problem = self.problem()
        if problem != self.was:
            if problem == "own_address_stale":
                self.proxy.event("own_address", what="lost", failures=self.failures)
            self.was = problem
        if self.stopped.is_set() or self.proxy.switches() is not None:
            return
        now = self.proxy.clock()
        with self.lock:
            last = self.checked_at
            wait = self.refresh_every if not self.failures else \
                min(self.refresh_every, OWN_RETRY * 2 ** min(self.failures - 1, 8))
        if last is None or now - last >= wait or now < last - OWN_CLOCK_SLACK:
            self.refresh()

    def refresh(self) -> bool:
        """One round: ask every service at once, wait for their budgets, count. True when two agreed."""
        with self.round_lock:
            answers: dict = {}
            blind: set = set()
            with self.lock:
                ask = [service for service in self.services if service[0] not in self.busy]
                self.busy.update(host for host, _ in ask)
            threads = [threading.Thread(target=self._ask, args=(service, answers, blind), daemon=True,
                                        name="netproxy-own-ask") for service in ask]
            for thread in threads:
                thread.start()
            end = time.monotonic() + OWN_ROUND_SECONDS + 1
            for thread in threads:
                thread.join(max(0.0, end - time.monotonic()))
            with self.lock:
                blinded = len(blind)
            return self._count(answers, len(ask), blinded)

    def _ask(self, service, answers: dict, blind: set) -> None:
        host, path = service
        ip = None
        try:
            ip = self.proxy.own_fetch(host, path, OWN_ROUND_SECONDS)
        except Refuse as exc:
            if exc.code == "OWN_ADDRESS":   # its name resolves to a learned address: it could not be asked
                with self.lock:
                    blind.add(host)
        except Exception as exc:
            sys.stderr.write(f"aether-netproxy: own address: {host}: {type(exc).__name__}\n")
        with self.lock:
            self.busy.discard(host)
            if ip is not None:
                answers[host] = ip

    def _count(self, answers: dict, asked: int, blind: int = 0) -> bool:
        now = self.proxy.clock()
        before = self.problem()
        with self.lock:
            votes: dict = {}
            for ip in dict(answers).values():   # a copy: an answer that comes after the budget is not counted
                votes[ip] = votes.get(ip, 0) + 1
            winners = frozenset(ip for ip, count in votes.items() if count >= OWN_AGREE)
            self.checked_at = now
            self.rounds += 1
            self.asked, self.answered = asked, sum(votes.values())
            self.blind = blind
            if not winners or blind:
                # No agreement, or one with services left out (two that agree could be hiding the rest): it does
                # not count as fresh. What two agreed on is still denied (one more address denied is harmless).
                # An answer that is no address this learner knows means the address may have changed: doubt,
                # and the proxy closes (problem) until a whole round agrees. A doubted address is not denied (a
                # liar alone denies nothing), only blanked in the log.
                for ip in winners:
                    self.kept[ip] = now
                self._trim(now, winners | self.current)
                for ip in votes:
                    if ip not in self.kept:
                        self.doubt[ip] = now
                for ip in sorted(self.doubt, key=self.doubt.get)[:max(0, len(self.doubt) - OWN_KEEP_MAX)]:
                    del self.doubt[ip]
                self.failures += 1
                return False
            self.doubt.clear()
            changed = bool(self.current) and winners != self.current
            for ip in winners:
                self.kept[ip] = now
            self.current, self.agreed_at, self.failures = winners, now, 0
            self.agreed = max(votes[ip] for ip in winners)
            self._trim(now, winners)
            if changed:
                self.changes += 1
                self.changed_at = now
            numbers = {"agreed": self.agreed, "answered": self.answered, "asked": asked}
        if changed:
            self.proxy.event("own_address", what="changed", **numbers)
        elif before is not None:
            self.proxy.event("own_address", what="learned", **numbers)
        self.was = None
        return True

    def _trim(self, now: float, keep) -> None:
        """Forget what is older than ``own_address_keep_days`` and all but the newest OWN_KEEP_MAX (never
        ``keep``). Called with the lock held."""
        for ip in [ip for ip, seen in self.kept.items() if now - seen > self.keep and ip not in keep]:
            del self.kept[ip]
        for ip in sorted(self.kept, key=self.kept.get)[:max(0, len(self.kept) - OWN_KEEP_MAX)]:
            if ip not in keep:
                del self.kept[ip]


def _rounded(t):
    return None if t is None else round(t, 3)


OWN_BLANK = "<own-address>"


def _blank(text: str, hidden: list) -> str:
    """``text`` with every hidden address blanked where it stands as a whole dotted quad, or in the dashed form
    of wildcard-DNS names (203-0-113-7.example.org): 203.0.113.7 inside 1203.0.113.70 is another address; inside
    x.203.0.113.7.example.org or ?ip=203.0.113.7 it is this one. Other spellings (hex, one integer, percent
    escapes) are not recognised (docs/m42.md §2.2)."""
    forms = [form for address in hidden for form in {address, address.replace(".", "-")}]
    if not any(form in text for form in forms):
        return text
    return re.sub("(?<![0-9])(?:" + "|".join(re.escape(form) for form in forms) + ")(?![0-9])", OWN_BLANK, text)


# ----------------------------------------------------------------------
# The proxy
# ----------------------------------------------------------------------

class _Conn:
    def __init__(self, cid, sock, deadline: float):
        self.cid = cid
        self.socks = [sock] if sock is not None else []   # None: one of the proxy's own requests
        self.deadline = deadline
        self.killed = None

    def kill(self, code: str) -> None:
        if self.killed is None:
            self.killed = code
        for sock in list(self.socks):
            try:   # the fd itself (not SSLSocket.shutdown): wakes a thread blocked in recv or a handshake
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass


class _Exchange:
    def __init__(self, sock, rec):
        self.reply = sock          # where the guest's answer goes (the TLS socket once a tunnel is open)
        self.can_reply = True      # False between "200 Connection established" and a finished handshake
        self.replied = False       # the upstream's head has gone to the guest
        self.rec = rec
        self.site = None           # 12-20: the browser site of this request, if any


def _fresh_state(day: str) -> dict:
    return {"version": 1, "day": day, "requests": 0, "bytes_in": 0, "bytes_out": 0, "blocked": 0, "hosts": {},
            "arrivals": [], "accepted": [], "bytes_recent": [], "hosts_recent": {}, "blocked_recent": [],
            "cuts": [], "starts": [], "sites": {}}


class Proxy:
    """One accept loop, one thread per connection, one ticker (flags, deadlines, state and status files).

    Test-only knobs (constructor arguments, never config keys): ``listen`` "tcp:127.0.0.1:0" or "unix:PATH"
    with an injected ``peer_cid``; ``lab_networks`` treated as public; ``own_addresses``; ``upstream_ports``
    mapping 80/443 to lab servers; ``upstream_context``; ``clock``; ``learner`` in place of OwnAddress."""

    def __init__(self, config: dict, *, resolver=None, peer_cid=None, listen: str = "vsock", lab_networks=(),
                 own_addresses=None, upstream_ports=None, upstream_context=None, clock=time.time, learner=None):
        self.config = config
        self.clock = clock
        self.resolver = resolver or system_resolve
        self.peer_cid = peer_cid or (lambda sock, addr: addr[0] if isinstance(addr, tuple) else None)
        self.listen_spec = listen
        self.lab = [ipaddress.ip_network(n) for n in lab_networks]
        if own_addresses is None:
            own_addresses = local_addresses()
        self.own = {ipaddress.ip_address(a.split("%")[0]) for a in own_addresses if _parses(a)}
        self.deny = [ipaddress.ip_network(n, strict=False) for n in config["deny_addresses"]]
        self.deny_texts = [str(n.network_address) for n in self.deny if n.num_addresses == 1]
        self.refused_names = tuple(n for n in {socket.gethostname().lower()} if _hostname_ok(n))
        self.upstream_ports = dict(upstream_ports or {})
        self.upstream_context = upstream_context or default_upstream_context()
        self.state_dir = Path(config["state_dir"])
        self.log_dir = Path(config["log_dir"])
        self.cut_path = self.state_dir / "cut.json"
        self.state_path = self.state_dir / "state.json"
        self.status_path = self.state_dir / "status.json"
        self.lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.conns: set = set()
        self.own_conns: set = set()   # the proxy's own requests (the own-address learner's)
        self.per_cid: dict = {}
        self.refusals: dict = {}
        self.buckets: dict = {}
        self.dirty = False
        self.status_last = None
        self.status_written = 0.0
        # 12-14 (review): a full day's log is a gate (gate() refuses until local midnight), and so is a log that
        # cannot be written; room is kept below the cap for the lines of the connections already open
        self.log_reserve = (config["connections_total"] + 1) * (2 * config["url_max"] + 4096)
        self.log_broken = False
        self.log_capped_day = None
        today = self._day(self.clock())
        try:
            if (self.log_dir / f"requests-{today}.jsonl").stat().st_size + self.log_reserve > \
                    config["log_cap_bytes"]:
                self.log_capped_day = today   # a restart does not reopen a full day
        except OSError:
            pass
        self.state = self._load_state()
        self.certs = CertStore(self.state_dir, config["openssl"], config["cert_days"], config["cert_renew_days"],
                               config["cert_cache_max"], config["mint_rate"])
        self.learner = learner if learner is not None else OwnAddress(self)
        self.listener = None
        self.address = None
        self.stopped = threading.Event()
        self.threads: list = []

    # -- life ----------------------------------------------------------
    def start(self) -> None:
        for folder in (self.state_dir, self.log_dir):
            if not folder.is_dir():
                raise SetupError(f"{folder} is missing")
        self.certs.check()
        self.listener = self._listen()
        self.record_start()
        self._prune_logs()
        self.event("start", pid=os.getpid(), listen=self.describe())
        self.flush(force=True)
        for target in (self._accept_loop, self._tick_loop):
            thread = threading.Thread(target=target, daemon=True, name=f"netproxy-{target.__name__}")
            thread.start()
            self.threads.append(thread)
        self.learner.start()   # asks at once; until two services agree, gate() answers own_address_unknown

    def _listen(self) -> socket.socket:
        spec = self.listen_spec
        if spec == "vsock":
            family = getattr(socket, "AF_VSOCK", None)
            if family is None:
                raise SetupError("this system has no AF_VSOCK")
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.bind((socket.VMADDR_CID_ANY, self.config["listen_port"]))
        elif spec.startswith("unix:"):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.bind(spec[5:])
        elif spec.startswith("tcp:127.0.0.1:"):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", int(spec.rsplit(":", 1)[1])))
        else:
            raise SetupError(f"cannot listen on {spec!r}")
        sock.listen(64)
        sock.settimeout(0.25)
        self.address = sock.getsockname()
        return sock

    def describe(self) -> str:
        if self.listen_spec == "vsock":
            return f"vsock:{self.config['listen_port']}"
        if self.listen_spec.startswith("tcp:"):
            return f"tcp:127.0.0.1:{self.address[1]}"
        return self.listen_spec

    def stop(self) -> None:
        if self.stopped.is_set():
            return
        self.stopped.set()
        if self.listener is not None:
            try:
                self.listener.close()
            except OSError:
                pass
        self.kill_all("STOPPED")
        self.learner.stop()
        for thread in self.threads:
            thread.join(timeout=3)
        with self.lock:
            self._save_state()
        status = self.status()
        status["state"] = "stopped"
        try:
            atomic_write(self.status_path, json.dumps(status).encode(), 0o644)
        except OSError:
            pass
        self.event("stop")

    # -- state ---------------------------------------------------------
    def _day(self, t: float) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(t))

    def _load_state(self) -> dict:
        fresh = _fresh_state(self._day(self.clock()))
        try:
            raw = self.state_path.read_bytes()
        except FileNotFoundError:
            return fresh
        except OSError as exc:
            raise SetupError(f"cannot read {self.state_path}: {exc}") from None
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or any(not isinstance(data.get(k, v), type(v)) for k, v in fresh.items()):
                raise ValueError("wrong shape")
        except ValueError as exc:
            # 12-14 (security review): budgets and the cut history must survive a crash; a state that cannot be
            # read keeps the proxy down rather than starting from zero
            raise SetupError(f"{self.state_path} is unreadable ({exc}); the proxy stays off until the user "
                             "looks at it (sudo rm it to start from zero)") from None
        fresh.update(data)
        return fresh

    def _save_state(self) -> None:
        atomic_write(self.state_path, json.dumps(self.state, separators=(",", ":")).encode(), 0o600)
        self.dirty = False

    def _roll(self, now: float) -> None:
        day = self._day(now)
        if self.state["day"] != day:
            self.state.update(day=day, requests=0, bytes_in=0, bytes_out=0, blocked=0, hosts={}, sites={})
            self.dirty = True
            self._prune_logs()

    def _prune(self, now: float) -> None:
        st = self.state
        st["arrivals"] = [t for t in st["arrivals"] if now - t < 10]
        st["accepted"] = [t for t in st["accepted"] if now - t < 3600]
        st["bytes_recent"] = [b for b in st["bytes_recent"] if now - b[0] < 600]
        st["hosts_recent"] = {h: t for h, t in st["hosts_recent"].items() if now - t < 3600}
        st["blocked_recent"] = [t for t in st["blocked_recent"] if now - t < 600]

    def record_start(self) -> None:
        """A crash loop is an anomaly too (a guest that can crash the proxy must not launder its limits)."""
        with self.lock:
            now = self.clock()
            self.state["starts"] = [t for t in self.state["starts"] if now - t < 3600] + [now]
            self._save_state()
            starts = len(self.state["starts"])
        if starts > self.config["restarts_per_hour"]:
            self.cut("RESTARTS", {"starts_hour": starts})

    # -- accounting ----------------------------------------------------
    def note_arrival(self) -> None:
        with self.lock:
            now = self.clock()
            self.state["arrivals"] = [t for t in self.state["arrivals"] if now - t < 10] + [now]
            count = len(self.state["arrivals"])
            self.dirty = True
        if count > self.config["spike_requests_10s"]:
            self.cut("REQUEST_SPIKE", {"requests_10s": count})
            raise Refuse("CUT", "request spike")

    def admit(self, host: str) -> None:
        c = self.config
        with self.lock:
            now = self.clock()
            self._roll(now)
            self._prune(now)
            st = self.state
            if st["requests"] >= c["requests_per_day"]:
                raise Refuse("BUDGET", "the day's request budget is used up")
            if st["bytes_in"] >= c["daily_bytes_in"]:
                raise Refuse("BUDGET", "the day's download budget is used up")
            if st["bytes_out"] >= c["daily_bytes_out"]:
                raise Refuse("BUDGET", "the day's upload budget is used up")
            if len(st["accepted"]) >= c["requests_per_hour"]:
                raise Refuse("RATE", "too many requests this hour")
            if sum(1 for t in st["accepted"] if now - t < 60) >= c["requests_per_minute"]:
                raise Refuse("RATE", "too many requests this minute")
            if st["hosts"].get(host, 0) >= c["host_per_day"]:
                raise Refuse("RATE", f"enough requests to {host} today")
            cut = None
            if host not in st["hosts"] and len(st["hosts"]) + 1 > c["hosts_per_day"]:
                cut = ("HOSTS_DAY", {"hosts_day": len(st["hosts"]) + 1})
            elif host not in st["hosts_recent"] and len(st["hosts_recent"]) + 1 > c["hosts_per_hour"]:
                cut = ("HOSTS_HOUR", {"hosts_hour": len(st["hosts_recent"]) + 1})
            if cut:
                self.cut(*cut)
                raise Refuse("CUT", "too many distinct hosts")
            if not self._take(("host", host), c["host_rate"], c["host_burst"], now):
                raise Refuse("RATE", f"slow down for {host}")
            st["requests"] += 1
            st["accepted"].append(now)
            st["hosts"][host] = st["hosts"].get(host, 0) + 1
            st["hosts_recent"][host] = now
            self.dirty = True

    # -- browser sites (12-20) -------------------------------------------
    def site_of(self, host: str):
        """The browser site ``host`` belongs to, or None (none configured, or the off flag present)."""
        sites = self.config["browser_sites"]
        if not sites or os.path.lexists(self.config["browser_off_flag"]):
            return None
        return next((s for s in sites if any(host == x or host.endswith("." + x) for x in s["suffixes"])), None)

    def site_arrival(self, site) -> None:
        """A request for a browser site leaves the global spike count for the site's own."""
        with self.lock:
            now = self.clock()
            if self.state["arrivals"]:
                self.state["arrivals"].pop()
            box = self.state["sites"].setdefault(site["name"], {"requests": 0, "bytes_out": 0})
            box["arrivals"] = [t for t in box.get("arrivals", []) if now - t < 10] + [now]
            count = len(box["arrivals"])
            self.dirty = True
        if count > site["spike_requests_10s"]:
            self.cut("REQUEST_SPIKE", {"requests_10s": count, "site": site["name"]})
            raise Refuse("CUT", "request spike")

    def admit_site(self, host: str, site) -> None:
        c = self.config
        with self.lock:
            now = self.clock()
            self._roll(now)
            self._prune(now)
            st = self.state
            box = st["sites"].setdefault(site["name"], {"requests": 0, "bytes_out": 0})
            box["accepted"] = [t for t in box.get("accepted", []) if now - t < 60]
            if box["requests"] >= site["requests_per_day"]:
                raise Refuse("BUDGET", f"the day's requests for {site['name']} are used up")
            if st["bytes_in"] >= c["daily_bytes_in"]:
                raise Refuse("BUDGET", "the day's download budget is used up")
            if box["bytes_out"] >= site["daily_bytes_out"]:
                raise Refuse("BUDGET", f"the day's upload budget for {site['name']} is used up")
            if len(box["accepted"]) >= site["requests_per_minute"]:
                raise Refuse("RATE", f"too many requests to {site['name']} this minute")
            if st["hosts"].get(host, 0) >= site["host_per_day"]:
                raise Refuse("RATE", f"enough requests to {host} today")
            cut = None
            if host not in st["hosts"] and len(st["hosts"]) + 1 > c["hosts_per_day"]:
                cut = ("HOSTS_DAY", {"hosts_day": len(st["hosts"]) + 1})
            elif host not in st["hosts_recent"] and len(st["hosts_recent"]) + 1 > c["hosts_per_hour"]:
                cut = ("HOSTS_HOUR", {"hosts_hour": len(st["hosts_recent"]) + 1})
            if cut:
                self.cut(*cut)
                raise Refuse("CUT", "too many distinct hosts")
            if not self._take(("host", host), float(site["host_rate"]), float(site["host_burst"]), now):
                raise Refuse("RATE", f"slow down for {host}")
            box["requests"] += 1
            box["accepted"].append(now)
            st["hosts"][host] = st["hosts"].get(host, 0) + 1
            st["hosts_recent"][host] = now
            self.dirty = True

    def add_site_bytes_out(self, site, n: int) -> None:
        with self.lock:
            self._roll(self.clock())
            box = self.state["sites"].setdefault(site["name"], {"requests": 0, "bytes_out": 0})
            if box["bytes_out"] + n > site["daily_bytes_out"]:
                raise Refuse("BUDGET", f"the day's upload budget for {site['name']} is used up")
            box["bytes_out"] += n
            self.dirty = True

    def _take(self, key, rate: float, burst: float, now: float) -> bool:
        tokens, last = self.buckets.get(key, (float(burst), now))
        tokens = min(float(burst), tokens + max(0.0, now - last) * rate)
        ok = tokens >= 1
        self.buckets[key] = (tokens - 1 if ok else tokens, now)
        if len(self.buckets) > 20000:
            self.buckets = {key: self.buckets[key]}
        return ok

    def add_bytes_out(self, n: int) -> None:
        with self.lock:
            self._roll(self.clock())
            if self.state["bytes_out"] + n > self.config["daily_bytes_out"]:
                raise Refuse("BUDGET", "the day's upload budget is used up")
            self.state["bytes_out"] += n
            self.dirty = True

    def inbound_room(self) -> int:
        with self.lock:
            self._roll(self.clock())
            return self.config["daily_bytes_in"] - self.state["bytes_in"]

    def add_bytes_in(self, n: int) -> bool:
        """Count n inbound bytes; True when the day's budget is now used up."""
        with self.lock:
            now = self.clock()
            self._roll(now)
            st = self.state
            st["bytes_in"] += n
            second = int(now)
            if st["bytes_recent"] and st["bytes_recent"][-1][0] == second:
                st["bytes_recent"][-1][1] += n
            else:
                st["bytes_recent"].append([second, n])
            st["bytes_recent"] = [b for b in st["bytes_recent"] if now - b[0] < 600]
            recent = sum(b[1] for b in st["bytes_recent"])
            self.dirty = True
            over = st["bytes_in"] > self.config["daily_bytes_in"]
        if recent > self.config["spike_bytes_10min"]:
            self.cut("BYTE_SPIKE", {"bytes_10min": recent})
        return over

    def note_blocked(self, code: str) -> None:
        if code in NOT_BLOCKS:
            return
        with self.lock:
            now = self.clock()
            self._roll(now)
            self.state["blocked"] += 1
            count = 0
            if code in POLICY_BLOCKS:
                self.state["blocked_recent"] = [t for t in self.state["blocked_recent"] if now - t < 600] + [now]
                count = len(self.state["blocked_recent"])
            self.dirty = True
        if count > self.config["blocked_per_10min"]:
            self.cut("BLOCKED", {"blocked_10min": count})

    def note_refusal(self, cid, code: str, detail: str = "") -> None:
        """A refusal before any request was read (wrong CID, busy, off, garbage): counted every time, logged at most
        once a minute per (CID, code) with the count, so a flood cannot fill the log."""
        self.note_blocked(code)
        with self.lock:
            now = self.clock()
            key = (cid, code)
            entry = self.refusals.get(key)
            if entry is not None and now - entry[0] < 60:
                entry[1] += 1
                return
            count = 1 + (entry[1] if entry else 0)
            self.refusals[key] = [now, 0]
            if len(self.refusals) > 4096:
                self.refusals = {key: self.refusals[key]}
        self.log({"cid": cid, "method": None, "scheme": None, "host": None, "port": None, "path": None,
                  "status": HTTP_STATUS.get(code), "bytes_in": 0, "bytes_out": 0, "ms": 0, "address": None,
                  "verdict": code, "count": count, "detail": detail[:200]})

    # -- switches ------------------------------------------------------
    def gate(self):
        """None when the network is on, else ("OFF", by) or ("CUT", reason). Fails closed: also while the
        household's own public address is not known, or what is known is too old (12-14)."""
        found = self.switches()
        if found is not None:
            return found
        problem = self.learner.problem()
        if problem is not None:
            return ("OFF", problem)
        return None

    def switches(self):
        """The flags, the log and the cut: what stops the proxy's own requests too (off means nothing leaves)."""
        c = self.config
        try:
            os.lstat(c["root_flag"])
            return ("OFF", "root_flag")
        except FileNotFoundError:
            pass
        except OSError:
            return ("OFF", "root_flag_unreadable")
        try:
            if not stat.S_ISDIR(os.stat(c["flag_dir"]).st_mode):
                return ("OFF", "flag_dir_missing")
        except OSError:
            return ("OFF", "flag_dir_missing")
        try:
            os.lstat(os.path.join(c["flag_dir"], "OFF"))
            return ("OFF", "flag")
        except FileNotFoundError:
            pass
        except OSError:
            return ("OFF", "flag_unreadable")
        if self.log_broken:
            return ("OFF", "log_unwritable")
        cut = self.read_cut()
        if cut is not None:
            return ("CUT", str(cut.get("reason")))
        if self.log_capped_day == self._day(self.clock()):
            return ("CUT", "LOG_CAP")   # after the cut's 6 h too: nothing is served that could not be logged
        return None

    def read_cut(self, lift: bool = True):
        with self.lock:
            try:
                raw = self.cut_path.read_bytes()
            except FileNotFoundError:
                return None
            except OSError:
                return {"reason": "CUT_UNREADABLE", "at": None, "until": None, "sticky": True}
            try:
                cut = json.loads(raw)
                if not isinstance(cut, dict):
                    raise ValueError
                until = cut.get("until")
                if until is not None:
                    until = float(until)
            except (ValueError, TypeError):
                return {"reason": "CUT_UNREADABLE", "at": None, "until": None, "sticky": True}
            if lift and until is not None and self.clock() >= until:
                try:
                    self.cut_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    return cut
                self.event("lift", reason=cut.get("reason"))
                return None
            return cut

    def cut(self, reason: str, numbers=None) -> None:
        """Write cut.json and close every connection. The first cut in sticky_hours lifts itself after cut_hours;
        a second one stays until the user removes the file (sudo rm /var/lib/aether-net/cut.json)."""
        with self.lock:
            if self.read_cut() is not None:
                return
            now = self.clock()
            recent = [t for t in self.state["cuts"] if now - t < self.config["sticky_hours"] * 3600]
            sticky = bool(recent)
            record = {"reason": reason, "at": now, "until": None if sticky else now + self.config["cut_hours"] * 3600,
                      "sticky": sticky, "numbers": numbers or {}}
            self.state["cuts"] = recent + [now]
            atomic_write(self.cut_path, json.dumps(record).encode(), 0o644)
            self._save_state()
            self.kill_all("CUT")
        self.event("cut", **record)

    def kill_all(self, code: str, own: bool = True) -> None:
        """Close every guest connection, and (``own``) the proxy's own requests."""
        with self.lock:
            for conn in list(self.conns) + (list(self.own_conns) if own else []):
                conn.kill(code)

    def cid_allowed(self, cid) -> bool:
        return isinstance(cid, int) and not isinstance(cid, bool) and \
            any(a <= cid <= b for a, b in self.config["allowed_cids"])

    # -- files ---------------------------------------------------------
    def log(self, rec: dict) -> None:
        """One line per request in today's file. Reaching the cap (less the reserve kept for open connections)
        cuts the network and keeps it shut until local midnight (gate()); a line is still written while it
        fits. A write that fails turns the network off (``log_unwritable``) until the proxy is restarted: it
        never serves requests it cannot log."""
        now = self.clock()
        # the household's public address is in no log, not even when a guest sends it (as an IP literal, in a
        # path, in a Host header): where the text of a learned or hand-listed address appears, it is blanked
        hidden = self.learner.texts() + self.deny_texts
        if hidden:
            rec = {key: _blank(value, hidden) if isinstance(value, str) else value for key, value in rec.items()}
        line = (json.dumps({"t": round(now, 3), **rec}, separators=(",", ":")) + "\n").encode("ascii")
        day = self._day(now)
        path = self.log_dir / f"requests-{day}.jsonl"
        cap = self.config["log_cap_bytes"]
        size, capped, broken = 0, False, None
        with self.log_lock:
            try:
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    pass
                written = size + len(line) <= cap
                if written:
                    _append(path, line)
                    size += len(line)
                if self.log_capped_day != day and (not written or size + self.log_reserve > cap):
                    self.log_capped_day, capped = day, True
            except OSError as exc:
                if not self.log_broken:
                    self.log_broken, broken = True, exc
        if broken is not None:
            sys.stderr.write(f"aether-netproxy: the request log cannot be written ({broken!r}); the network is "
                             "off until the proxy is restarted\n")
            self.event("log_unwritable", error=repr(broken)[:200])
            self.kill_all("OFF")
        elif capped:
            self.cut("LOG_CAP", {"log_bytes": size})

    def event(self, kind: str, **fields) -> None:
        line = (json.dumps({"t": round(self.clock(), 3), "event": kind, **fields}, separators=(",", ":")) + "\n")
        path = self.log_dir / "events.jsonl"
        with self.log_lock:
            try:
                if path.exists() and path.stat().st_size > 10 * MB:
                    return
                _append(path, line.encode("ascii"))
            except OSError:
                pass

    def _prune_logs(self) -> None:
        horizon = self._day(self.clock() - self.config["log_keep_days"] * 86400)
        try:
            for path in self.log_dir.glob("requests-*.jsonl"):
                if path.name[9:19] < horizon:
                    path.unlink(missing_ok=True)
        except OSError:
            pass

    def status(self) -> dict:
        gate = self.gate()
        with self.lock:
            now = self.clock()
            self._roll(now)
            st = self.state
            cut = self.read_cut(lift=False)
            today = {"day": st["day"], "requests": st["requests"], "bytes_in": st["bytes_in"],
                     "bytes_out": st["bytes_out"], "hosts": len(st["hosts"]), "blocked": st["blocked"]}
            connections = len(self.conns)
        state = "on" if gate is None else ("cut" if gate[0] == "CUT" else "off")
        if cut is None and state == "cut":   # LOG_CAP after its cut lifted: shut until local midnight
            t = time.localtime(now)
            cut = {"reason": gate[1], "at": None, "sticky": False,
                   "until": time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, 0, 0, 0, 0, 0, -1))}
        return {"version": VERSION, "state": state, "off_by": gate[1] if state == "off" else None,
                "cut": {k: cut.get(k) for k in ("reason", "at", "until", "sticky")} if cut else None,
                # times and counts only: no address, learned or configured, is ever in this file
                "own_address": {**self.learner.status(), "manual": len(self.deny)},
                "today": today, "connections": connections, "ca_sha256": self.certs.ca_sha256(),
                "pid": os.getpid(), "updated": round(now, 3)}

    def flush(self, force: bool = False) -> None:
        """state.json when it changed; status.json when it changed, and at least once a minute (a heartbeat:
        vmctl calls the proxy absent when the file is old)."""
        with self.lock:
            if self.dirty or force:
                self._save_state()
        status = self.status()
        compare = {k: v for k, v in status.items() if k != "updated"}
        if force or compare != self.status_last or self.clock() - self.status_written >= 60:
            atomic_write(self.status_path, json.dumps(status).encode(), 0o644)
            self.status_last = compare
            self.status_written = self.clock()

    def tick(self) -> None:
        gate = self.gate()
        if gate is not None:   # an unknown or stale own address closes the guests' connections, not the
            self.kill_all(gate[0], own=self.switches() is not None)   # requests that are learning it
        now = time.monotonic()
        with self.lock:
            for conn in list(self.conns) + list(self.own_conns):
                if now > conn.deadline:
                    conn.kill("TIMEOUT")
        self.flush()

    def _tick_loop(self) -> None:
        while not self.stopped.wait(self.config["tick"]):
            try:
                self.tick()
            except Exception as exc:   # never let the ticker die silently: the switches depend on it
                sys.stderr.write(f"aether-netproxy: tick failed: {exc!r}\n")
                self.kill_all("OFF")

    # -- connections ---------------------------------------------------
    def _accept_loop(self) -> None:
        c = self.config
        while not self.stopped.is_set():
            try:
                sock, addr = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if self.stopped.is_set():
                    return
                time.sleep(0.05)
                continue
            try:
                cid = self.peer_cid(sock, addr)
            except Exception:
                cid = None
            if not self.cid_allowed(cid):
                sock.close()
                self.note_refusal(cid, "REFUSED_CID")
                continue
            with self.lock:
                busy = sum(self.per_cid.values()) >= c["connections_total"] or \
                    self.per_cid.get(cid, 0) >= c["connections_per_vm"]
                if not busy:
                    self.per_cid[cid] = self.per_cid.get(cid, 0) + 1
            if busy:
                _quick_reply(sock, refusal("BUSY", "too many open connections"))
                self.note_refusal(cid, "BUSY")
                continue
            threading.Thread(target=self._serve, args=(sock, cid), daemon=True).start()

    def _serve(self, sock, cid) -> None:
        conn = _Conn(cid, sock, time.monotonic() + self.config["request_timeout"])
        with self.lock:
            self.conns.add(conn)
        rec = {"cid": cid, "method": None, "scheme": None, "host": None, "port": None, "path": None,
               "status": None, "bytes_in": 0, "bytes_out": 0, "ms": 0, "address": None, "verdict": "ok"}
        ex = _Exchange(sock, rec)
        started = time.monotonic()
        detail = ""
        try:
            gate = self.gate()
            if gate is not None:
                raise Refuse(gate[0], f"the network is {'cut' if gate[0] == 'CUT' else 'off'} ({gate[1]})")
            self._handle(conn, ex)
            if conn.killed:
                raise Refuse(conn.killed)
        except Refuse as exc:
            code = conn.killed or exc.code
            rec["verdict"], detail = code, str(exc)
            if ex.can_reply and not ex.replied and code in HTTP_STATUS:
                rec["status"] = HTTP_STATUS[code]
                try:
                    ex.reply.settimeout(2)
                    ex.reply.sendall(refusal(code, str(exc)))
                except OSError:
                    pass
        except Closed:
            rec["verdict"] = conn.killed or "CLOSED"
        except OSError as exc:   # ssl.SSLError included: the guest went away mid-answer
            rec["verdict"], detail = conn.killed or "CLOSED", str(exc)
        except Exception as exc:   # a bug must not take the proxy down; it is logged and visible
            rec["verdict"], detail = "ERROR", repr(exc)
            sys.stderr.write(f"aether-netproxy: request failed: {exc!r}\n")
        finally:
            for s in conn.socks:
                try:
                    s.close()
                except OSError:
                    pass
            with self.lock:
                self.conns.discard(conn)
                left = self.per_cid.get(cid, 1) - 1
                if left > 0:
                    self.per_cid[cid] = left
                else:
                    self.per_cid.pop(cid, None)
            rec["ms"] = int((time.monotonic() - started) * 1000)
            code = rec["verdict"]
            if rec["method"] is None:
                if code not in ("ok", "CLOSED", "STOPPED"):
                    self.note_refusal(cid, code, detail)
            else:
                self.note_blocked(code)
                if code != "ok" and detail and detail != code:
                    rec["detail"] = detail[:200]
                self.log(rec)

    def _handle(self, conn: _Conn, ex: _Exchange) -> None:
        c, rec = self.config, ex.rec
        deadline = time.monotonic() + c["head_timeout"]
        head, rest = read_head(ex.reply, c["head_max"], deadline)
        method, target, headers = parse_head(head, c["headers_max"])
        rec["method"] = method
        self.note_arrival()
        if method == "CONNECT":
            host = self._connect_target(target, rec)
            if rest:
                raise Refuse("BAD_REQUEST", "data was sent before the tunnel opened")
            self._no_body(headers)
            self._no_upgrade(headers)
            context = self.certs.context(host)
            sock = ex.reply
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            sock.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            ex.can_reply = False
            tls = context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
            conn.socks = [tls]
            ex.reply = tls
            try:
                tls.do_handshake()
            except OSError:
                if conn.killed:
                    raise Refuse(conn.killed) from None
                sni = getattr(tls, "aether_sni", "")
                if sni != "" and (sni or "").lower().rstrip(".") != host:
                    raise Refuse("SNI_MISMATCH", f"SNI {sni!r} is not {host}") from None
                raise Refuse("CLIENT_TLS", "the guest's TLS handshake failed") from None
            if getattr(tls, "aether_sni", None) != host:
                raise Refuse("SNI_MISMATCH", "the SNI must equal the CONNECT host")
            ex.can_reply = True
            head, rest = read_head(tls, c["head_max"], time.monotonic() + c["head_timeout"])
            method, target, headers = parse_head(head, c["headers_max"])
            rec["method"] = method
            if not target.startswith("/"):
                raise Refuse("BAD_REQUEST", "inside a tunnel only origin-form (/path) is accepted")
            path = target
            rec["path"] = path[:c["url_max"]]
            self._check_host_header(headers, host, 443)
        else:
            host, path = self._absolute_target(target, rec)
            self._check_host_header(headers, host, 80)
        site = ex.site = self.site_of(host)
        if site is not None:
            rec["site"] = site["name"]
            self.site_arrival(site)
        length = self._check_request(method, path, headers, host, site)
        body = b""
        if method == "POST":
            if (first(headers, "expect") or "").lower() == "100-continue" and not rest:
                ex.reply.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            body = read_exact(ex.reply, length, rest, time.monotonic() + c["head_timeout"])
        # 12-14 (security review): from here on the guest is only written to, never read. Bytes it sent after the
        # request are dropped, so a CONNECT can never become a two-way channel past the one request.
        if site is not None:
            self.admit_site(host, site)
        else:
            self.admit(host)
        address = self._vet(host)
        rec["address"] = address
        request = self._outbound(method, host, path, headers, body, site)
        if site is not None:
            self.add_site_bytes_out(site, len(request))
        else:
            self.add_bytes_out(len(request))
        rec["bytes_out"] = len(request)
        upstream = self._connect(address, rec["port"], host, rec["scheme"], conn)
        try:
            upstream.sendall(request)
        except socket.timeout:
            raise Refuse("TIMEOUT", "the upstream did not take the request") from None
        except OSError as exc:
            raise Refuse(conn.killed or "UPSTREAM", f"sending: {exc}") from None
        self._relay(upstream, ex, conn, method == "HEAD")

    def _connect_target(self, target: str, rec: dict) -> str:
        rec.update(scheme="https")
        host, sep, port = target.rpartition(":")
        if not sep or not port.isdigit():
            raise Refuse("BAD_REQUEST", "CONNECT needs host:443")
        rec["port"] = int(port) if len(port) < 6 else None
        rec["host"] = host[:253]
        if port != "443":
            raise Refuse("PORT", f"CONNECT goes to port 443 only, not {port}")
        host = check_host(host, self.refused_names)
        rec["host"] = host
        self._not_reserved(host)
        return host

    def _not_reserved(self, host: str) -> None:
        if self.learner.reserved(host):   # before any lookup, certificate or connection
            raise Refuse("RESERVED_HOST", f"{host} is kept for the proxy's own use")
        # 12-14 (review): a name that spells the household's address (x.<address>.nip.io, <a-b-c-d>.sslip.io) is
        # refused here, before any lookup, certificate or state entry, so the address reaches no file; the
        # message carries the name with the address blanked
        shown = _blank(host, self.learner.texts() + self.deny_texts)
        if shown != host:
            raise Refuse("OWN_ADDRESS", f"{shown} names the household's own public address")

    def _absolute_target(self, target: str, rec: dict):
        low = target[:8].lower()
        if low.startswith("https://"):
            raise Refuse("BAD_REQUEST", "https goes through CONNECT")
        if not low.startswith("http://"):
            raise Refuse("BAD_REQUEST", "this is a proxy: send absolute-form http:// requests or CONNECT")
        rec.update(scheme="http", port=80)
        rest = target[7:]
        cuts = [i for i in (rest.find("/"), rest.find("?")) if i >= 0]
        split = min(cuts) if cuts else len(rest)
        authority, path = rest[:split], rest[split:] or "/"
        if path.startswith("?"):
            path = "/" + path
        rec["path"] = path[:self.config["url_max"]]
        if "@" in authority:
            raise Refuse("BAD_REQUEST", "no user names or passwords in URLs")
        if authority.startswith("["):
            raise Refuse("HOST_SYNTAX", "IP literals are not served, only names")
        host, sep, port = authority.partition(":")
        rec["host"] = host[:253]
        if sep:
            if not port.isdigit():
                raise Refuse("BAD_REQUEST", "malformed port")
            rec["port"] = int(port) if len(port) < 6 else None
            if port != "80":
                raise Refuse("PORT", f"plain http goes to port 80 only, not {port}")
        host = check_host(host, self.refused_names)
        rec["host"] = host
        self._not_reserved(host)
        return host, path

    @staticmethod
    def _check_host_header(headers, host: str, port: int) -> None:
        value = first(headers, "host")
        if value is None:
            raise Refuse("HOST_MISMATCH", "the Host header is missing")
        value = value.lower()
        if value.endswith(f":{port}"):
            value = value[:-len(f":{port}")]
        if value.rstrip(".") != host:
            raise Refuse("HOST_MISMATCH", f"Host {value!r} is not {host}")

    @staticmethod
    def _no_body(headers) -> None:
        if first(headers, "transfer-encoding") is not None:
            raise Refuse("BODY", "Transfer-Encoding is not accepted; send Content-Length")
        length = first(headers, "content-length")
        if length is not None and length != "0":
            raise Refuse("BODY", "no body here")

    @staticmethod
    def _no_upgrade(headers) -> None:
        tokens = {t.strip().lower() for t in (first(headers, "connection") or "").split(",")}
        if first(headers, "upgrade") is not None or first(headers, "http2-settings") is not None or "upgrade" in tokens:
            raise Refuse("UPGRADE", "no protocol upgrades (websocket, h2c)")

    def _check_request(self, method: str, path: str, headers, host: str, site=None) -> int:
        if len(path) > self.config["url_max"]:
            raise Refuse("URL_TOO_LONG", f"the URL is longer than {self.config['url_max']}")
        self._no_upgrade(headers)
        if first(headers, "transfer-encoding") is not None:
            raise Refuse("BODY", "Transfer-Encoding is not accepted; send Content-Length")
        value = first(headers, "content-length")
        if value is not None and (not value.isdigit() or len(value) > 12):
            raise Refuse("BAD_REQUEST", "malformed Content-Length")
        length = int(value) if value is not None else 0
        if method in ("GET", "HEAD") or (method == "OPTIONS" and site is not None):
            # 12-21 (M54): a browser site also gets the CORS preflight; YouTube's player sends one before it asks
            # jnn-pa.googleapis.com for the token its stream needs. Like a GET it carries no body.
            if length:
                raise Refuse("BODY", f"a {method} has no body")
            return 0
        if method == "POST":
            # 12-14 (review): the path is matched as segments, never as a string prefix, and a path an origin
            # server could normalise elsewhere (/search/../admin, /search/%2e%2e/x, /search%2Fx) is refused
            bare = path.split("?", 1)[0]
            if _odd_post_path(bare):
                raise Refuse("METHOD", f"POST to {host}: dot segments, encoded dots or slashes, or a backslash")
            rule = ({"max_body": site["max_body"]} if site is not None else
                    next((r for r in self.config["post_allow"] if r["host"] == host and _under(bare, r["path"])),
                         None))
            if rule is None:
                raise Refuse("METHOD", f"POST to {host}{bare} is not on the allowlist")
            if value is None:
                raise Refuse("BODY", "a POST needs Content-Length")
            if length > rule["max_body"]:
                raise Refuse("BODY", f"the body is larger than {rule['max_body']} bytes")
            return length
        raise Refuse("METHOD", f"{method} is not allowed (GET, HEAD; POST only on the allowlist; OPTIONS on a browser site)")

    def _vet(self, host: str) -> str:
        try:
            addresses = list(self.resolver(host))
        except Refuse:
            raise
        except (OSError, UnicodeError) as exc:
            raise Refuse("DNS_FAILED", f"cannot resolve {host}: {exc}") from None
        if not addresses:
            raise Refuse("DNS_FAILED", f"{host} has no addresses")
        for address in addresses:
            ip = ipaddress.ip_address(str(address).split("%")[0])
            if ip in self.own:
                raise Refuse("HOST_ADDRESS", f"{host} resolves to {address}, an address of the G16")
            # neither message repeats the address: the household's public address is in no log (and the manual
            # list may hold it too)
            if self.learner.denies(ip):
                raise Refuse("OWN_ADDRESS", f"{host} resolves to the household's own public address")
            if any(ip in net for net in self.deny):
                raise Refuse("DENIED_ADDRESS", f"{host} resolves to an address on the deny list")
            if ip.version != 4:
                raise Refuse("PRIVATE_ADDRESS", f"{host} resolves to {address}: IPv6 is not served")
            if not (is_public(str(ip)) or any(ip in net for net in self.lab)):
                raise Refuse("PRIVATE_ADDRESS", f"{host} resolves to {address}, which is not a public address")
        return str(addresses[0])

    def _outbound(self, method: str, host: str, path: str, headers, body: bytes, site=None) -> bytes:
        if site is not None:  # 12-20: a browser site gets the browser's own headers (no hop-by-hop, no framing)
            lines = [f"{method} {path} HTTP/1.1", f"Host: {host}"]
            for key, value in headers:
                if key not in DROP_REQUEST and _TOKEN.match(key.encode("ascii", "replace")) \
                        and _PRINTABLE_LONG.match(value):
                    lines.append(f"{key}: {value}")
            if not first(headers, "user-agent"):
                lines.append(f"User-Agent: {self.config['user_agent']}")
            if method == "POST":
                lines.append(f"Content-Length: {len(body)}")
            lines.append("Connection: close")
            return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body
        lines = [f"{method} {path} HTTP/1.1", f"Host: {host}", f"User-Agent: {self.config['user_agent']}"]
        for key, title in FORWARD:
            value = first(headers, key)
            if value is not None and _PRINTABLE.match(value):
                lines.append(f"{title}: {value}")
        if (first(headers, "cache-control") or "").lower() == "no-cache":
            lines.append("Cache-Control: no-cache")
        if method == "POST":
            kind = first(headers, "content-type")
            if kind is not None and _PRINTABLE.match(kind):
                lines.append(f"Content-Type: {kind}")
            lines.append(f"Content-Length: {len(body)}")
        lines.append("Connection: close")
        return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body

    def _connect(self, address: str, port: int, host: str, scheme: str, conn: _Conn, timeout=None):
        real = self.upstream_ports.get(port, port)
        try:
            raw = socket.create_connection((address, real), timeout=timeout or self.config["idle_timeout"])
        except socket.timeout:
            raise Refuse("TIMEOUT", "the upstream did not answer") from None
        except OSError as exc:
            raise Refuse("UPSTREAM", f"cannot connect: {exc.strerror or exc}") from None
        conn.socks.append(raw)
        if conn.killed:
            raise Refuse(conn.killed)
        if scheme != "https":
            return raw
        try:
            tls = self.upstream_context.wrap_socket(raw, server_hostname=host)
        except ssl.SSLCertVerificationError as exc:
            raise Refuse("UPSTREAM_TLS", f"the upstream certificate does not verify: {exc.verify_message}") from None
        except ssl.SSLError as exc:
            raise Refuse("UPSTREAM_TLS", f"upstream TLS failed: {exc.reason or exc}") from None
        except socket.timeout:
            raise Refuse("TIMEOUT", "the upstream TLS handshake timed out") from None
        except OSError as exc:
            raise Refuse(conn.killed or "UPSTREAM", f"upstream TLS: {exc}") from None
        conn.socks.append(tls)
        return tls

    def own_fetch(self, host: str, path: str, budget: float) -> ipaddress.IPv4Address:
        """One request of the proxy's own, to an IP-echo service: the address it answered, or Refuse.

        It takes the guests' upstream path (one lookup, every answer vetted, the connection pinned, TLS verified
        against the system store for the name) and nothing of a guest's: the host and path are the config's, the
        headers are fixed. It is not charged to any budget, rate or connection limit, so a guest can neither
        spend it nor starve it. It is logged as the proxy's own (``own: true``, no CID); the answer's body is
        never logged, and no message here repeats it."""
        started = time.monotonic()
        deadline = started + budget
        rec = {"cid": None, "own": True, "method": "GET", "scheme": "https", "host": host, "port": 443,
               "path": path, "status": None, "bytes_in": 0, "bytes_out": 0, "ms": 0, "address": None,
               "verdict": "ok"}
        conn = _Conn(None, None, deadline)
        with self.lock:
            self.own_conns.add(conn)
        detail = ""
        left = lambda: max(0.1, deadline - time.monotonic())   # noqa: E731
        try:
            switch = self.switches()
            if switch is not None:
                raise Refuse(switch[0], f"the network is off or cut ({switch[1]})")
            address = self._vet(host)
            rec["address"] = address
            if conn.killed:   # a switch, a cut or the stop came during the lookup
                raise Refuse(conn.killed)
            request = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: {OWN_USER_AGENT}\r\n"
                       "Accept: text/plain\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n").encode("ascii")
            upstream = self._connect(address, 443, host, "https", conn, timeout=left())
            upstream.settimeout(left())
            upstream.sendall(request)
            rec["bytes_out"] = len(request)
            head, rest = read_head(upstream, 8192, deadline, strict=False)
            rec["bytes_in"] = len(head)
            status, _, length = parse_response_head(head)
            rec["status"] = status
            if status != 200:
                raise Refuse("OWN_ANSWER", f"the service answered {status}")
            if length is not None and length > OWN_ANSWER_MAX:
                raise Refuse("OWN_ANSWER", "the answer is too long for an address")
            want = OWN_ANSWER_MAX + 1 if length is None else length
            body = bytearray(rest[:want])
            while len(body) < want:
                upstream.settimeout(left())
                chunk = upstream.recv(want - len(body))
                if not chunk:
                    break
                body += chunk
            rec["bytes_in"] += len(body)
            if len(body) > OWN_ANSWER_MAX or (length is not None and len(body) < length):
                raise Refuse("OWN_ANSWER", "the answer is too long for an address, or was cut short")
            return parse_own_answer(bytes(body))
        except Refuse as exc:
            rec["verdict"], detail = conn.killed or exc.code, str(exc)
            raise
        except Closed:
            rec["verdict"] = conn.killed or "UPSTREAM"
            raise Refuse(rec["verdict"], "the service closed without an answer") from None
        except OSError as exc:   # a timeout, a reset, TLS breaking off: the kind, never bytes of an answer
            rec["verdict"] = conn.killed or ("TIMEOUT" if isinstance(exc, socket.timeout) else "UPSTREAM")
            detail = type(exc).__name__
            raise Refuse(rec["verdict"], detail) from None
        finally:
            for sock in conn.socks:
                try:
                    sock.close()
                except OSError:
                    pass
            with self.lock:
                self.own_conns.discard(conn)
            rec["ms"] = int((time.monotonic() - started) * 1000)
            if detail and detail != rec["verdict"]:
                rec["detail"] = detail[:200]
            if rec["bytes_out"] or rec["verdict"] != "STOPPED":   # a request the stop caught before it left
                self.log(rec)

    def _relay(self, upstream, ex: _Exchange, conn: _Conn, head_only: bool) -> None:
        c, rec = self.config, ex.rec
        idle = c["idle_timeout"]
        total, rest, interim = 0, b"", 0
        while True:
            try:
                head, rest = read_head(upstream, 65536, time.monotonic() + idle, rest, strict=False)
            except Closed:
                raise Refuse(conn.killed or "UPSTREAM", "the upstream closed without an answer") from None
            except Refuse as exc:
                raise Refuse(conn.killed or ("TIMEOUT" if exc.code == "TIMEOUT" else "UPSTREAM_PROTOCOL"),
                             str(exc)) from None
            except OSError as exc:
                raise Refuse(conn.killed or "UPSTREAM", f"reading the answer: {exc}") from None
            total += len(head)
            status, out, length = parse_response_head(head, cookies=ex.site is not None)
            if status == 101:
                raise Refuse("UPSTREAM_PROTOCOL", "the upstream switched protocols")
            if 100 <= status < 200:   # 100 Continue, 103 Early Hints: dropped
                interim += 1
                if interim > 5:
                    raise Refuse("UPSTREAM_PROTOCOL", "too many interim answers")
                continue
            break
        if total > c["max_response_bytes"]:
            raise Refuse("CUT_SIZE", "the answer is larger than the limit")
        if len(head) > self.inbound_room():
            raise Refuse("BUDGET", "the day's download budget is used up")
        self.add_bytes_in(len(head))
        ex.reply.settimeout(idle)
        ex.reply.sendall(out)
        ex.replied = True
        rec["status"], rec["bytes_in"] = status, total
        remaining = 0 if head_only or status in (204, 304) else length
        chunks = ChunkedEnd() if remaining is None and _is_chunked(out) else None
        data = rest
        upstream.settimeout(idle)
        while True:
            if conn.killed:
                raise Refuse(conn.killed)
            if data:
                if remaining is not None:
                    data = data[:remaining]
                elif chunks is not None:
                    end = chunks.feed(data)
                    if end is not None:   # the last chunk: send it, then the body is whole
                        data, remaining = data[:end], end
                if total + len(data) > c["max_response_bytes"]:
                    raise Refuse("CUT_SIZE", "the answer is larger than the limit")
                room = self.inbound_room()
                spent = len(data) > room
                if spent:   # forward what the day's budget still allows, then stop
                    data = data[:max(0, room)]
                self.add_bytes_in(len(data))
                total += len(data)
                rec["bytes_in"] = total
                ex.reply.sendall(data)
                if spent:
                    raise Refuse("BUDGET", "the day's download budget is used up")
                if remaining is not None:
                    remaining -= len(data)
            if remaining == 0:
                return
            if time.monotonic() > conn.deadline:
                raise Refuse("TIMEOUT", "the request took too long")
            try:
                data = upstream.recv(65536)
            except socket.timeout:
                raise Refuse(conn.killed or "TIMEOUT", "the upstream went quiet") from None
            except OSError as exc:
                raise Refuse(conn.killed or "UPSTREAM", f"reading the answer: {exc}") from None
            if not data:
                if conn.killed:
                    raise Refuse(conn.killed)
                if remaining is None:
                    return
                raise Refuse("UPSTREAM", "the upstream closed early")


def _is_chunked(head: bytes) -> bool:
    return any(line.lower().startswith(b"transfer-encoding:") and b"chunked" in line.lower()
               for line in head.split(b"\r\n"))


def _odd_post_path(path: str) -> bool:
    """A POST path that an origin server might resolve to somewhere else than it reads."""
    low = path.lower()
    return "\\" in path or any(e in low for e in ("%2e", "%2f", "%5c")) or \
        any(s in (".", "..") for s in path.split("/"))


def _under(path: str, allowed: str) -> bool:
    """``path`` is ``allowed`` or below it, segment by segment (/post matches /post and /post/x, not /postx)."""
    return path == allowed or path.startswith(allowed.rstrip("/") + "/")


def _append(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    try:
        os.fchmod(fd, 0o644)
        os.write(fd, data)
    finally:
        os.close(fd)


def _quick_reply(sock, data: bytes) -> None:
    try:
        sock.settimeout(1)
        sock.sendall(data)
    except OSError:
        pass
    finally:
        sock.close()


def _parses(address: str) -> bool:
    try:
        ipaddress.ip_address(address.split("%")[0])
        return True
    except ValueError:
        return False


# ----------------------------------------------------------------------
# Command line
# ----------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="aether-netproxy", description="the VM's filtering proxy (M42)")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init-ca", help="make the CA once (as aethernet)")
    init.add_argument("--config", default=str(DEFAULT_CONFIG))
    init.add_argument("--new", action="store_true", help="replace the CA (then rebuild golden-net)")
    check = sub.add_parser("check-config", help="check a config file (net-setup.sh runs it before installing)")
    check.add_argument("--config", default=str(DEFAULT_CONFIG))
    check.add_argument("--service", action="store_true", help="also check what the service itself demands")
    serve = sub.add_parser("serve", help="run the proxy")
    serve.add_argument("--config", default=str(DEFAULT_CONFIG))
    serve.add_argument("--test", action="store_true", help="the pre-root live test (docs/m42.md §9)")
    serve.add_argument("--max-seconds", type=float)
    serve.add_argument("--listen", help="with --test only: tcp:127.0.0.1:PORT or unix:PATH instead of vsock")
    serve.add_argument("--test-cid", type=int, help="with --listen: the CID every connection is taken to have")
    args = parser.parse_args(argv)
    try:
        if os.geteuid() == 0:
            raise SetupError("aether-netproxy never runs as root")
        config_path = Path(args.config)
        if args.command == "check-config":
            config = load_config(config_path)
            if args.service:
                check_service_config(config)
            print(f"{config_path}: ok" + (" (for the service too)" if args.service else ""))
            return 0
        if args.command == "init-ca":
            config = load_config(config_path)
            store = CertStore(config["state_dir"], config["openssl"], config["cert_days"], config["cert_renew_days"],
                              config["cert_cache_max"], config["mint_rate"])
            sha = store.init_ca(new=args.new, hostnames=(socket.gethostname(), socket.getfqdn()))
            print(f"CA {store.ca_crt}\nSHA-256 fingerprint {sha}")
            return 0
        return _serve_main(args, config_path)
    except (SetupError, Refuse) as exc:
        print(f"aether-netproxy: {exc}", file=sys.stderr)
        return 2


def check_service_config(config: dict) -> None:
    """What the service needs beyond a valid config (12-14). is_public() passes the household's own public
    address, and a name resolving to it would hairpin to the router, so the service must be able to learn that
    address: at least OWN_SERVICES_MIN echo services (two must agree, one may be down). ``deny_addresses`` is an
    optional extra and may be empty: a hand-kept list goes stale with a dynamic address. --test and check-config
    take fewer services (the proxy then stays closed until two agree, which with fewer than two is for ever)."""
    if len(config["own_address_services"]) < OWN_SERVICES_MIN:
        raise SetupError(f"own_address_services has fewer than {OWN_SERVICES_MIN} entries: the proxy learns the "
                         "household's public address from them and denies it; two must agree and one may be "
                         "down (docs/m42.md §2.2)")


def _serve_main(args, config_path: Path) -> int:
    if not args.test:
        if args.listen or args.test_cid is not None or args.max_seconds is not None:
            raise SetupError("--listen, --test-cid and --max-seconds are for --test only")
        check_install(Path(__file__).resolve(), config_path)
    config = load_config(config_path)
    if not args.test:
        check_service_config(config)
    peer_cid = None
    listen = "vsock"
    if args.test:
        check_test_config(config, config_path, args.max_seconds)
        if args.listen:
            if not (args.listen.startswith("tcp:127.0.0.1:") or args.listen.startswith("unix:")):
                raise SetupError("--listen is tcp:127.0.0.1:PORT or unix:PATH")
            if args.test_cid is None:
                raise SetupError("--listen needs --test-cid")
            listen, test_cid = args.listen, args.test_cid
            peer_cid = lambda sock, addr: test_cid   # noqa: E731
        hard = threading.Timer(args.max_seconds + 10, os._exit, (3,))
        hard.daemon = True
        hard.start()
    proxy = Proxy(config, peer_cid=peer_cid, listen=listen)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    proxy.start()
    print(f"aether-netproxy: listening on {proxy.describe()} for CIDs {config['allowed_cids']}", flush=True)
    end = time.monotonic() + args.max_seconds if args.test else None
    while not stop.wait(0.5):
        if end is not None and time.monotonic() > end:
            break
    proxy.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
