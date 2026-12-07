"""Network component: the gateway as capabilities (M9)."""

from __future__ import annotations

import time
from collections import Counter, deque

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .firewall import Blocked
from .gateway import Gateway, readable


class Network(AbstractComponent):
    name = "Network"

    def __init__(self, gateway: Gateway | None = None, history: int = 100):
        super().__init__()
        self.gateway = gateway or Gateway()
        self.recent: deque[dict] = deque(maxlen=history)
        self.counts: Counter = Counter()

    def define(self, dmz):
        dmz.capability(
            "Network.Fetch",
            Schema.struct(url=Schema(str, description="http(s) URL of a public web page")),
            "Read a public web page (GET) through the gateway; returns title, text and links. "
            "Private, local and LAN addresses are refused.",
            Risk.MEDIUM,
        )
        dmz.capability("Network.Status", None, "Gateway rules and recent requests", Risk.LOW)
        dmz.event("Network.Blocked", Schema.struct(url=str, code=str, reason=str, requester=str),
                  "The gateway refused a request")

    def on_request(self, name, params):
        if name == "Network.Status":
            firewall = self.gateway.firewall
            return Result.completed(source=self.name, value={
                "allow_domains": list(firewall.allow_domains), "deny_domains": list(firewall.deny_domains),
                "ports": list(firewall.ports), "counts": dict(self.counts), "recent": list(self.recent)[-10:],
            })
        if name != "Network.Fetch":
            return super().on_request(name, params)

        url, requester = params["url"].strip(), self.requester or "unknown"
        started = time.monotonic()
        try:
            response = self.gateway.fetch(url)
        except Blocked as exc:
            self._note(url, requester, exc.code, started)
            self.push("Network.Blocked", {"url": url[:300], "code": exc.code, "reason": str(exc),
                                          "requester": requester})
            return self.reject(exc.code, str(exc))
        self._note(url, requester, str(response.status), started, response.address)
        page = readable(response)
        return Result.completed(source=self.name, message=f"{response.status} {response.url}", value=page)

    def _note(self, url, requester, outcome, started, address=""):
        self.counts["blocked" if not outcome.isdigit() else "fetched"] += 1
        self.recent.append({"url": url[:300], "requester": requester, "outcome": outcome, "address": address,
                            "ms": round((time.monotonic() - started) * 1000)})
