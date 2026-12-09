"""Built-in template permission extension.

Every provider now asks `skill.filter` before it renders a prompt, searches, or exposes a skill
operation. This extension supplies one simple policy: read the user's explicit allowlist from an
in-memory store, or return ``None`` (unrestricted) when the user has no entry. It also owns the
small `/skill-permissions` page used to change that store.

This is a template, not a production authorisation service. Replace `InMemorySkillPermissionStore`
with a `SkillPermissionStore` backed by the deployment's source of truth; the provider and page
contracts do not change.
"""

from __future__ import annotations

from typing import Any

from reflux.sdk import h
from reflux.sdk.types import Accrete

from .page import PAGE, allow, deny, page, reset
from .store import STORE


def _nav(scope: Any, props: dict[str, Any]) -> Accrete:
    """A nav entry so the template page is reachable from the shell."""
    ctx = scope.ctx
    return h.loom(
        h.button("权限"),
        sink=lambda _value: ctx.go(PAGE),
        submit=["button"],
        id="nav-skill-permissions",
    )


def register(api) -> None:
    @api.hook("skill.filter")
    async def filter_skills(ev) -> set[str] | None:
        return STORE.allowed(ev.user_id)

    api.page(PAGE, title="技能权限", auth=True)(page)
    api.uplink("skill_permissions.allow", auth=True)(allow)
    api.uplink("skill_permissions.deny", auth=True)(deny)
    api.uplink("skill_permissions.reset", auth=True)(reset)
    api.region("nav", key="skill-permissions")(_nav)
