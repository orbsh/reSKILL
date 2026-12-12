"""The internal write surface for a skill that has no runtime.

A subprocess skill cannot touch a `Slot`: it POSTs nodes here, naming the turn it belongs to. The
route is internal — not announced, not stable, guarded by a token the app generates at startup — and
it exists only to cross a process boundary (DESIGN §8). An in-process skill does not need it.
"""

from __future__ import annotations

import json
import secrets
from typing import Any

from reflux.sdk import parse
from reflux.server import Response

__all__ = ["SkillIngress", "ingress"]

TurnKey = tuple[str, str, int]


class SkillIngress:
    """Turns in flight, by `(user, session, turn)`, and the route that writes into them."""

    def __init__(self) -> None:
        self.token = secrets.token_urlsafe(24)
        self._turns: dict[TurnKey, Any] = {}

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
        if request.method != "POST":
            return _json(405, {"error": "POST only"})
        if not self._authorized(request):
            return _json(401, {"error": "unauthorized"})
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

    def _authorized(self, request: Any) -> bool:
        wanted = f"Bearer {self.token}"
        headers = getattr(request, "headers", {}) or {}
        for name, value in headers.items():
            if str(name).lower() == "authorization" and str(value) == wanted:
                return True
        return False


def _json(status: int, payload: dict[str, Any]) -> Response:
    return Response(status, json.dumps(payload), "application/json")


ingress = SkillIngress()
