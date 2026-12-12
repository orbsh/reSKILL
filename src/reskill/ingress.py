"""The internal write surface for a skill that has no runtime.

A subprocess skill cannot touch a `Slot`: it POSTs nodes here, naming the turn it belongs to. The
route is internal — `/internal/*` and `/admin/*` answer only to peers on an allow list, which is the
loopback unless a deployment widens it. The check reads `Request.peer`, the socket's own address, so
a forwarded header cannot buy access.

Config: `RESKILL_INGRESS_ALLOW`, comma-separated addresses or CIDR blocks (default `127.0.0.1/32`
and `::1/128`).
"""

from __future__ import annotations

import ipaddress
import json
import os
from typing import Any

from reflux.sdk import parse
from reflux.server import Response

__all__ = ["DEFAULT_ALLOW", "SkillIngress", "ingress", "internal_only"]

ALLOW_ENV = "RESKILL_INGRESS_ALLOW"
DEFAULT_ALLOW = ("127.0.0.1/32", "::1/128")

TurnKey = tuple[str, str, int]


def _networks(entries: list[str] | tuple[str, ...]) -> tuple[Any, ...]:
    networks = []
    for entry in entries:
        try:
            networks.append(ipaddress.ip_network(str(entry).strip(), strict=False))
        except ValueError:
            continue
    return tuple(networks) or _networks(DEFAULT_ALLOW)


def _configured() -> list[str]:
    raw = os.environ.get(ALLOW_ENV, "")
    return [entry.strip() for entry in raw.split(",") if entry.strip()] or list(DEFAULT_ALLOW)


class SkillIngress:
    """Turns in flight, by `(user, session, turn)`, and the guarded route that writes into them."""

    def __init__(self, allowed: list[str] | None = None) -> None:
        self.allowed = _networks(list(allowed) if allowed is not None else _configured())
        self._turns: dict[TurnKey, Any] = {}

    def check(self, request: Any) -> Response | None:
        """`None` when the socket peer is allowed; a 403 otherwise (an unreadable peer fails closed)."""
        peer = str(getattr(request, "peer", None) or "")
        try:
            address = ipaddress.ip_address(peer.split("%", 1)[0])
        except ValueError:
            return _json(403, {"error": "internal route: peer not allowed"})
        if address.version == 6 and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        for network in self.allowed:
            if address in network:
                return None
        return _json(403, {"error": "internal route: peer not allowed"})

    def bind(self, user: str, session: str, turn: int, views: Any) -> None:
        """Remember where a live turn writes; a later POST finds the same slot."""
        self._turns[(user or "", session, turn)] = views

    def unbind(self, user: str, session: str, turn: int) -> None:
        self._turns.pop((user or "", session, turn), None)

    def write(self, user: str, session: str, turn: int, nodes: list[Any]) -> int:
        """Append validated nodes to that turn's view slot, in the order given."""
        views = self._turns.get((user or "", session, turn))
        if views is None:
            raise KeyError("no live turn for that user/session/turn")
        for node in nodes:
            views.append(parse(node))
        return len(nodes)

    def route(self, request: Any) -> Response:
        """`POST /internal/views` — one turn's nodes, from a skill that cannot reach a slot."""
        refused = self.check(request)
        if refused is not None:
            return refused
        if request.method != "POST":
            return _json(405, {"error": "POST only"})
        try:
            payload = json.loads(request.body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("body must be a JSON object")
            user = str(payload["user"])
            session = str(payload["session"])
            turn = int(payload["turn"])
            nodes = payload["nodes"]
            if not isinstance(nodes, list):
                raise ValueError("nodes must be a list")
            count = self.write(user, session, turn, nodes)
        except (KeyError, TypeError, ValueError) as exc:
            return _json(400, {"error": str(exc)})
        return _json(200, {"written": count})


def internal_only(request: Any) -> Response | None:
    """The same allow list for any other internal prefix (`/admin/*` has no route yet)."""
    return ingress.check(request)


def _json(status: int, payload: dict[str, Any]) -> Response:
    return Response(status, json.dumps(payload), "application/json")


ingress = SkillIngress()
