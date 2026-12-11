"""Skill visibility: the store contract and the per-request filter helper.

A provider scans and caches its catalog once. Visibility is a request-time projection over that
cache: the provider asks the `skill.filter` hook which names are visible for the current
`AgentContext`, then renders/filters from the cached tree. No provider should scan the filesystem
again, and no catalog should be mutated per user.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Protocol

from reskill.core.ext.skill import SkillSpec

__all__ = [
    "SkillFilterEvent",
    "SkillPermissionStore",
    "visible_names",
]


@dataclass(slots=True)
class SkillFilterEvent:
    """The cached skill metadata a filter may narrow for one request.

    A handler returns the names it considers visible, or ``None`` for "no opinion". The provider
    starts with every name and intersects the non-``None`` answers. The context carries the
    authenticated user; no user id is ever an input of a skill tool.
    """

    context: Any | None
    skills: list[SkillSpec]

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None


class SkillPermissionStore(Protocol):
    """Where a permission extension reads a user's visible skill names.

    ``None`` means "no restriction" and is the template's default. A set means exactly those
    names; an empty set hides everything. Persistent implementations (SQL, LDAP, an upstream API)
    implement the same two methods; the filter extension does not know which one it has.
    """

    def allowed(self, user_id: str | None) -> set[str] | None:
        """Visible names for this user, or ``None`` for unrestricted."""
        ...

    def set_allowed(self, user_id: str, names: Collection[str] | None) -> None:
        """Replace one user's explicit set; ``None`` restores unrestricted."""
        ...


async def visible_names(
    context: Any | None,
    skills: list[SkillSpec],
    *,
    hooks: Any = None,
) -> set[str]:
    """Dispatch the additive filter on `hooks` and intersect every opinion.

    No handler — or no table at all — means every skill is visible. An empty result means the filter
    hid everything. ``propagate=(Exception,)`` is deliberate: a broken permission backend denies
    rather than silently opening the catalog.

    The table is passed in (ADR 0008): the caller is an extension's handler, which holds the app it
    registered into; nothing here reaches for a process-wide pointer.
    """

    names = {spec.name for spec in skills}
    if hooks is None:
        return names
    results = await hooks.dispatch(
        "skill.filter",
        SkillFilterEvent(context=context, skills=list(skills)),
        propagate=(Exception,),
    )
    names = {spec.name for spec in skills}
    for result in results:
        if result is not None:
            names &= {str(name) for name in result}
    return names
