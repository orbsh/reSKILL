"""Shared state for the `skill_rbac` extension: the policy, the admin list, source resolution."""

from __future__ import annotations

import time
from typing import Any

import structlog

from reskill.core.ext.hooks import dispatch_first
from reskill.skills.rbac import RbacPolicy, RbacSourceEvent

log = structlog.get_logger(__name__)

POLICY = RbacPolicy()
ADMINS: set[str] = set()
RETRY_SECONDS = 5.0

_STATE: dict[str, Any] = {"source": None, "next_try": 0.0, "warned_version": ""}


def is_admin(user: str | None) -> bool:
    return bool(user) and user in ADMINS


def reset_state() -> None:
    """Tests: forget the resolved source so a new hook registration is picked up."""
    _STATE.update(source=None, next_try=0.0, warned_version="")
    POLICY.attach(None)


async def source() -> Any | None:
    """Resolve the `rbac.source` extension once; retry on a timer, never per request."""
    if _STATE["source"] is not None:
        return _STATE["source"]
    if time.monotonic() < _STATE["next_try"]:
        return None
    found = await dispatch_first("rbac.source", RbacSourceEvent())
    if found is None:
        _STATE["next_try"] = time.monotonic() + RETRY_SECONDS
        log.warning("skill-rbac-source-missing", retry_in=RETRY_SECONDS)
        return None
    _STATE["source"] = found
    POLICY.attach(found)
    log.info("skill-rbac-source", source=getattr(found, "name", type(found).__name__))
    return found
