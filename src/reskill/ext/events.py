"""The events reSKILL's own extension points carry.

A hook is a name and its handler's signature; the registry knows nothing about either. These
dataclasses are the few payloads reSKILL still passes as one argument — a session changed — and they
belong to the application, not to the mechanism (ADR 0008 §3: the mechanism moved to reflux, the
event families did not).

Fields are added, never removed: a handler written against the old shape keeps working.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class SessionEvent:
    """A session was attached, switched or detached."""

    context: Any | None
    session_id: str | None = None
    old_session_id: str | None = None
    reason: str = ""

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None

    @property
    def transport(self) -> str | None:
        if not self.context:
            return None
        return self.context.metadata.get("transport")
