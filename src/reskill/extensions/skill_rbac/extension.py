"""Built-in RBAC permission extension.

It owns one policy behind the existing `skill.filter` hook. The hook is registered before any I/O
and the policy starts unbound, which denies everything: the loader drops a failed extension's hooks
and continues, so "no handler" already means "every skill is visible" — a permission extension must
never be the second road to that state.

The data comes from an `rbac.source` extension (`rbac_sql` in this package). Resolution is lazy and
retried on a timer, so load order does not matter and a bad DSN denies instead of opening.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from pydantic import BaseModel, Field
from reflux.sdk import h
from reflux.sdk.types import Accrete

from . import state as state_module
from .page import (
    PAGE,
    assign,
    create_role,
    grant,
    page,
    refresh,
    revoke,
    unassign,
)
from .state import ADMINS, POLICY, source

log = structlog.get_logger(__name__)

_WARNED: dict[str, str] = {"version": ""}


class SkillRbacConfig(BaseModel):
    """Extension config; `ext.toml` defaults are overridden by `[extension.skill_rbac]`."""

    admin_users: list[str] = Field(default_factory=list)
    ttl: float = 5.0
    source_retry: float = 5.0


def _warn_unknown(snapshot: Any, catalog: set[str]) -> None:
    """A granted name that no provider knows is a typo or a deleted skill; say it once per version."""
    if snapshot.version == _WARNED["version"]:
        return
    _WARNED["version"] = snapshot.version
    granted: set[str] = set()
    for role in snapshot.roles.values():
        granted.update(role.allow)
    unknown = sorted(granted - catalog)
    if unknown:
        log.warning("skill-rbac-unknown-skills", count=len(unknown), skills=unknown[:20])


def _nav(scope: Any, props: dict[str, Any]) -> Accrete:
    """A nav entry so the admin page is reachable from the shell."""
    ctx = scope.ctx
    return h.loom(
        h.button("权限", variant="nav", route=PAGE),
        sink=lambda _value: ctx.go(PAGE),
        submit=["button"],
        id="nav-skill-rbac",
    )


def register(api) -> None:
    config = api.config(SkillRbacConfig)
    ADMINS.clear()
    ADMINS.update(str(user) for user in config.admin_users)
    POLICY.configure(ttl=config.ttl)
    state_module.RETRY_SECONDS = config.source_retry

    # Without a source every skill is hidden from every user — a silent outage, so the dependency is
    # declared and checked at startup rather than retried forever at request time.
    api.require("rbac.source")

    @api.hooks.skill.filter
    async def filter_skills(ctx, skills) -> set[str]:
        found = await source(api.app.hooks)
        if found is None:
            return set()
        snapshot = await asyncio.to_thread(POLICY.refresh)
        names = await asyncio.to_thread(POLICY.permissions, getattr(ctx, "user_id", None))
        if snapshot is not None:
            _warn_unknown(snapshot, {spec.name for spec in skills})
        return set(names)

    async def warm() -> None:
        """Resolve the source and build the snapshot before the first connection.

        The admin page's first draw reads `POLICY.status()`; lazy resolution would otherwise show
        "数据源：未加载" until the first filter call or admin action asked for the source.
        """
        if await source(api.app.hooks) is None:
            return
        await asyncio.to_thread(POLICY.refresh, force=True)

    api.app.startup(warm)

    api.page(PAGE, title="技能权限", auth=True)(page)
    api.uplink("skill_rbac.create", auth=True)(create_role)
    api.uplink("skill_rbac.grant", auth=True)(grant)
    api.uplink("skill_rbac.revoke", auth=True)(revoke)
    api.uplink("skill_rbac.assign", auth=True)(assign)
    api.uplink("skill_rbac.unassign", auth=True)(unassign)
    api.uplink("skill_rbac.refresh", auth=True)(refresh)
    api.region("nav", key="skill-rbac")(_nav)

    log.info("skill-rbac-ready", admins=len(ADMINS), ttl=config.ttl)
