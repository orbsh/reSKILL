"""The events reSKILL's own extension points carry.

A hook is a name and an object; the registry knows nothing about either. These dataclasses are the
fields reSKILL's points agreed on — a session changed, a turn moved, a context was composed — and they
belong to the application, not to the mechanism (ADR 0008 §3: the mechanism moved to reflux, the event
families did not).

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


@dataclass(slots=True)
class ContextEvent:
    """The messages of one turn are being composed; a handler may rewrite them."""

    context: Any | None
    messages: list[dict]

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None


@dataclass(slots=True)
class TurnEvent:
    """One turn's stage, its text, or the error that ended it."""

    context: Any | None
    user_message: str = ""
    content: str = ""
    error: str = ""
    stage: str = ""

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None

    @property
    def session_id(self) -> str | None:
        return getattr(self.context, "session_id", None) if self.context else None
