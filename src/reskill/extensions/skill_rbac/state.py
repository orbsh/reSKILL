"""Shared state for the `skill_rbac` extension: the policy, the admin list, source resolution."""

from __future__ import annotations

import time
import weakref
from typing import Any

import structlog

from reskill.skills.rbac import RbacPolicy, RbacSourceEvent

log = structlog.get_logger(__name__)

POLICY = RbacPolicy()
ADMINS: set[str] = set()
RETRY_SECONDS = 5.0

# One resolution per app: `rbac.source` is asked once, then cached against the table it was asked
# on (ADR 0008 — the table is the app's, and two apps in one process must not share the answer).
_STATE: weakref.WeakKeyDictionary[Any, dict[str, Any]] = weakref.WeakKeyDictionary()


def is_admin(user: str | None) -> bool:
    return bool(user) and user in ADMINS


def _state(hooks: Any) -> dict[str, Any]:
    return _STATE.setdefault(hooks, {"source": None, "next_try": 0.0, "warned_version": ""})


def reset_state() -> None:
    """Tests: forget the resolved source so a new hook registration is picked up."""
    _STATE.clear()
    POLICY.attach(None)


async def source(hooks: Any) -> Any | None:
    """Resolve the `rbac.source` extension once; retry on a timer, never per request."""
    state = _state(hooks)
    if state["source"] is not None:
        return state["source"]
    if time.monotonic() < state["next_try"]:
        return None
    found = await hooks.dispatch_first("rbac.source", RbacSourceEvent())
    if found is None:
        state["next_try"] = time.monotonic() + RETRY_SECONDS
        log.warning("skill-rbac-source-missing", retry_in=RETRY_SECONDS)
        return None
    state["source"] = found
    POLICY.attach(found)
    log.info("skill-rbac-source", source=getattr(found, "name", type(found).__name__))
    return found
