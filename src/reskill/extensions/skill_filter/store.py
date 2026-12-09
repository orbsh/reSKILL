"""A built-in template for a skill-visibility permission extension.

The template deliberately allows everyone by default: every provider filter point is wired, but the
store returns ``None`` (unrestricted) until the configuration page writes an explicit set. A real
deployment replaces `InMemorySkillPermissionStore` with the same `SkillPermissionStore` interface
backed by SQL, an identity provider, or another extension.
"""

from __future__ import annotations

from collections.abc import Collection


class InMemorySkillPermissionStore:
    """Process-local permission sets, for the template and for tests.

    ``None`` means unrestricted. An explicit set (including the empty set) is an allowlist. The page
    writes this object directly, so a change is visible to the next prompt/tool call without a
    restart or a filesystem scan.
    """

    def __init__(self) -> None:
        self._allowed: dict[str, set[str] | None] = {}

    def allowed(self, user_id: str | None) -> set[str] | None:
        if user_id is None:
            return None
        return self._allowed.get(user_id)

    def set_allowed(self, user_id: str, names: Collection[str] | None) -> None:
        if names is None:
            self._allowed.pop(user_id, None)
        else:
            self._allowed[user_id] = {str(name) for name in names}

    def snapshot(self, user_id: str | None) -> set[str] | None:
        value = self.allowed(user_id)
        return None if value is None else set(value)


STORE = InMemorySkillPermissionStore()
