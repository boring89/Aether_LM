"""Firewall and DNS control for the network gateway (M9).

The rule that matters is about *addresses*, not names: a connection may go
only to a globally routable IP address. Names are resolved first and every
answer is checked; if any answer is not global, the whole name is refused
(a name that resolves to both a public and a private address is an attack,
not a configuration). The gateway then connects to the vetted address
itself, so a second, different DNS answer (rebinding) is never used.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Iterable, Protocol
from urllib.parse import urlsplit


IP = ipaddress.IPv4Address | ipaddress.IPv6Address


class Blocked(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Resolver(Protocol):
    def resolve(self, host: str, port: int) -> list[str]: ...


class SystemResolver:
    """getaddrinfo, so the OS's own parsing of odd forms (127.1, 0x7f.0.0.1, 2130706433) is what gets checked."""

    def resolve(self, host: str, port: int) -> list[str]:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise Blocked("DNS_FAILED", f"cannot resolve {host}: {exc}") from exc
        return list(dict.fromkeys(info[4][0] for info in infos))


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None or ip.teredo is not None:
            return False  # tunnels can carry a private IPv4 inside
    return ip.is_global and not ip.is_multicast


def host_addresses() -> frozenset[str]:
    """This machine's own interface addresses: never a destination, even if globally routable."""
    found: set[str] = set()
    try:
        out = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, timeout=5).stdout
        found.update(m.split("%")[0] for m in re.findall(r"\binet6?\s+([0-9a-fA-F:.%]+)", out))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        found.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    return frozenset(found)


@dataclass
class Firewall:
    allow_domains: tuple[str, ...] = ("*",)
    deny_domains: tuple[str, ...] = ()
    schemes: tuple[str, ...] = ("https", "http")
    ports: tuple[int, ...] = (80, 443)
    # Only for tests and labs: networks treated as public. Never set in the default app.
    lab_networks: tuple[str, ...] = ()
    own_addresses: frozenset[str] | None = None   # None: discovered from this machine
    _lab: list = field(default_factory=list, init=False, repr=False)

    def __post_init__(self):
        self._lab = [ipaddress.ip_network(n) for n in self.lab_networks]
        if self.own_addresses is None:
            self.own_addresses = host_addresses()
        self._own = {ipaddress.ip_address(a) for a in self.own_addresses if _parses(a)}

    def check_url(self, url: str) -> tuple[str, str, int, str]:
        """Return (scheme, host, port, path+query) or raise Blocked."""
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError as exc:
            raise Blocked("BAD_URL", f"cannot parse {url!r}: {exc}") from exc
        scheme = parts.scheme.lower()
        if scheme not in self.schemes:
            raise Blocked("SCHEME", f"scheme {scheme or '(none)'!r} is not allowed")
        if parts.username or parts.password:
            raise Blocked("CREDENTIALS", "URLs with user names or passwords are not allowed")
        host = (parts.hostname or "").rstrip(".").lower()
        if not host:
            raise Blocked("BAD_URL", "no host")
        port = port or (443 if scheme == "https" else 80)
        if port not in self.ports:
            raise Blocked("PORT", f"port {port} is not allowed")
        if any(fnmatchcase(host, p) for p in self.deny_domains):
            raise Blocked("DOMAIN", f"{host} is on the deny list")
        if not any(fnmatchcase(host, p) for p in self.allow_domains):
            raise Blocked("DOMAIN", f"{host} is not on the allow list")
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        return scheme, host, port, path

    def check_addresses(self, host: str, addresses: Iterable[str]) -> str:
        """All answers must be public; return the one to connect to."""
        addresses = list(addresses)
        if not addresses:
            raise Blocked("DNS_FAILED", f"{host} has no addresses")
        for address in addresses:
            if ipaddress.ip_address(address.split("%")[0]) in self._own:
                raise Blocked("HOST_ADDRESS", f"{host} resolves to {address}, an address of this machine")
            if not (is_public(address) or self._in_lab(address)):
                raise Blocked("PRIVATE_ADDRESS", f"{host} resolves to {address}, which is not a public address")
        return addresses[0]

    def _in_lab(self, address: str) -> bool:
        ip = ipaddress.ip_address(address.split("%")[0])
        return any(ip in network for network in self._lab)


def _parses(address: str) -> bool:
    try:
        ipaddress.ip_address(address)
        return True
    except ValueError:
        return False
