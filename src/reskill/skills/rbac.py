"""Role-based permissions over skill names.

The seam is still ``skill.filter``: a policy answers "which names may this user see". This module
holds the policy and the storage contract behind it, so neither the providers nor the extensions
import each other. A source (SQL, memory, an identity provider) implements ``RoleSource``; the
policy builds one immutable snapshot of the role graph from it, caches masks per user, and returns
plain name sets.

Two rules are load-bearing:

- A policy with no source, no snapshot, or a failing source answers the empty set. The loader drops
  a failed extension's hooks and continues, so "no handler" already means "everything visible";
  this policy must never add a second path to that state.
- Grants are the only permissions. A role has one allow set; "not granted" is the only way to
  withhold, so there is no precedence rule anywhere.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from reskill.masks import Vocabulary

__all__ = [
    "Group",
    "MemoryRoleSource",
    "RbacPolicy",
    "Role",
    "RoleGraph",
    "RoleSnapshot",
    "RoleSource",
    "UserAssignment",
]


@dataclass(frozen=True, slots=True)
class Role:
    id: str
    name: str = ""
    allow: frozenset[str] = frozenset()
    description: str = ""


@dataclass(frozen=True, slots=True)
class Group:
    id: str
    parent: str | None = None
    name: str = ""


@dataclass(frozen=True, slots=True)
class UserAssignment:
    """What a user holds directly: roles and the groups they are a member of."""

    roles: frozenset[str] = frozenset()
    groups: frozenset[str] = frozenset()


class RoleGraph:
    """The group forest as an adjacency list, with the subtree walk done locally.

    Inheritance runs upward: an ancestor's effective permissions include every role its
    descendants hold, so the walk from a member's group is downward over the subtree. A parent that
    does not exist is treated as a root and reported; a cycle is refused, because a cyclic forest
    means the data is wrong and every later answer would inherit the error.
    """

    __slots__ = ("_parent", "_children", "warnings")

    def __init__(self, groups: Iterable[Group]) -> None:
        parent: dict[str, str | None] = {}
        warnings: list[str] = []
        for group in groups:
            if group.id in parent:
                raise ValueError(f"duplicate group id: {group.id!r}")
            parent[group.id] = group.parent
        for group_id, up in list(parent.items()):
            if up is not None and up not in parent:
                warnings.append(f"group {group_id!r} names a missing parent {up!r}; treated as a root")
                parent[group_id] = None
        self._parent = parent
        self.warnings = tuple(warnings)
        self._refuse_cycles()
        children: dict[str, list[str]] = {group_id: [] for group_id in parent}
        for group_id, up in parent.items():
            if up is not None:
                children[up].append(group_id)
        self._children = children

    def _refuse_cycles(self) -> None:
        state: dict[str, int] = {}
        for start in self._parent:
            path: list[str] = []
            node: str | None = start
            while node is not None and node not in state:
                state[node] = 1
                path.append(node)
                node = self._parent.get(node)
            if node is not None and state.get(node) == 1:
                raise ValueError(f"cycle in the group tree at {node!r}: {' -> '.join(path)}")
            for seen in path:
                state[seen] = 2

    def __len__(self) -> int:
        return len(self._parent)

    def subtree(self, group_id: str) -> tuple[str, ...]:
        """The group followed by every descendant, pre-order: the roles that reach its members."""
        if group_id not in self._parent:
            return ()
        out: list[str] = []
        stack = [group_id]
        while stack:
            node = stack.pop()
            out.append(node)
            stack.extend(reversed(self._children.get(node, ())))
        return tuple(out)


@dataclass(frozen=True, slots=True)
class RoleSnapshot:
    """One immutable read of the role graph, with the masks that belong to it."""

    version: str
    roles: Mapping[str, Role]
    graph: RoleGraph
    group_roles: Mapping[str, frozenset[str]]
    vocabulary: Vocabulary
    allow: Mapping[str, int]
    warnings: tuple[str, ...] = field(default=())

    def role_names(self) -> set[str]:
        return set(self.roles)


class RoleSource(Protocol):
    """Where a policy reads its graph, and where the admin page writes.

    ``version()`` must change on every write; it is the only cache-invalidation signal the policy
    has, and it is what makes a second process see an edit without a restart.
    """

    name: str

    def version(self) -> str:
        ...

    def snapshot(self) -> RoleSnapshot:
        ...

    def user_roles(self, user_id: str) -> UserAssignment:
        ...

    def create_role(self, name: str, description: str = "") -> str:
        ...

    def update_role(self, role_id: str, *, name: str | None = None, description: str | None = None) -> None:
        ...

    def delete_role(self, role_id: str) -> None:
        ...

    def set_role_skills(self, role_id: str, skills: Collection[str]) -> None:
        ...

    def assign_user_role(self, user_id: str, role_id: str) -> None:
        ...

    def revoke_user_role(self, user_id: str, role_id: str) -> None:
        ...

    def assign_group_role(self, group_id: str, role_id: str) -> None:
        ...

    def revoke_group_role(self, group_id: str, role_id: str) -> None:
        ...


def build_snapshot(
    version: str,
    roles: Iterable[Role],
    groups: Iterable[Group],
    group_roles: Mapping[str, Iterable[str]],
) -> RoleSnapshot:
    """Assemble the snapshot and its masks; the one place the vocabulary is decided."""
    role_map = {role.id: role for role in roles}
    graph = RoleGraph(groups)
    names: set[str] = set()
    for role in role_map.values():
        names.update(role.allow)
    vocabulary = Vocabulary(names)
    allow = {role_id: vocabulary.mask(role.allow) for role_id, role in role_map.items()}
    known = set(role_map)
    warnings = list(graph.warnings)
    for group_id, held in group_roles.items():
        for role_id in held:
            if role_id not in known:
                warnings.append(f"group {group_id!r} holds unknown role {role_id!r}; ignored")
    return RoleSnapshot(
        version=version,
        roles=role_map,
        graph=graph,
        group_roles={group_id: frozenset(held) for group_id, held in group_roles.items()},
        vocabulary=vocabulary,
        allow=allow,
        warnings=tuple(warnings),
    )


class RbacPolicy:
    """Snapshot cache, per-user mask cache, and the effective-set computation."""

    def __init__(self, *, ttl: float = 5.0) -> None:
        self._source: RoleSource | None = None
        self._snapshot: RoleSnapshot | None = None
        self._checked_at = 0.0
        self._ttl = ttl
        self._error = ""
        self._users: dict[tuple[str, str], frozenset[str]] = {}
        self._lock = threading.Lock()

    def attach(self, source: RoleSource | None) -> None:
        """Bind a source; ``None`` detaches (the next request may resolve a new one)."""
        with self._lock:
            if source is not self._source:
                self._snapshot = None
                self._users.clear()
            self._source = source
            self._checked_at = 0.0
            self._error = ""

    def configure(self, *, ttl: float | None = None) -> None:
        """Deployment knobs; ``ttl`` is the only one the policy owns."""
        if ttl is not None:
            self._ttl = max(0.0, float(ttl))

    @property
    def source(self) -> RoleSource | None:
        return self._source

    def status(self) -> dict[str, Any]:
        snapshot = self._snapshot
        return {
            "source": getattr(self._source, "name", None),
            "version": None if snapshot is None else snapshot.version,
            "roles": 0 if snapshot is None else len(snapshot.roles),
            "groups": 0 if snapshot is None else len(snapshot.graph),
            "warnings": () if snapshot is None else snapshot.warnings,
            "error": self._error,
        }

    def refresh(self, *, force: bool = False) -> RoleSnapshot | None:
        """Reload the graph when its version changed; deny (None) while the source fails.

        The version is read on every call — it is one cheap query and it is what makes a write in
        another process visible here. A failing source is not retried more often than ``ttl``.
        """
        source = self._source
        if source is None:
            return None
        now = time.monotonic()
        with self._lock:
            if self._error and not force and now - self._checked_at < self._ttl:
                return None
            try:
                version = source.version()
                if not force and self._snapshot is not None and self._snapshot.version == version:
                    self._checked_at = now
                    return self._snapshot
                snapshot = source.snapshot()
            except Exception as exc:  # noqa: BLE001 - a broken source denies, it does not open
                self._error = f"{type(exc).__name__}: {exc}"
                self._snapshot = None
                self._users.clear()
                self._checked_at = now
                return None
            self._error = ""
            self._snapshot = snapshot
            self._users.clear()
            self._checked_at = now
            return snapshot

    def permissions(self, user_id: str | None) -> frozenset[str]:
        """The names this user may see; empty for anonymous, unbound, or failing policies."""
        if not user_id:
            return frozenset()
        snapshot = self.refresh()
        if snapshot is None or self._source is None:
            return frozenset()
        key = (user_id, snapshot.version)
        with self._lock:
            cached = self._users.get(key)
        if cached is not None:
            return cached
        try:
            assignment = self._source.user_roles(user_id)
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            return frozenset()
        role_ids: set[str] = set(assignment.roles)
        for group_id in assignment.groups:
            for node in snapshot.graph.subtree(group_id):
                role_ids.update(snapshot.group_roles.get(node, ()))
        allow = 0
        for role_id in role_ids:
            allow |= snapshot.allow.get(role_id, 0)
        names = frozenset(snapshot.vocabulary.names_of(snapshot.vocabulary.normalize(allow)))
        with self._lock:
            self._users[key] = names
        return names


class MemoryRoleSource:
    """A process-local source: tests, and a deployment that does not want SQL yet."""

    name = "memory"

    def __init__(self) -> None:
        self._version = 1
        self._roles: dict[str, Role] = {}
        self._groups: dict[str, Group] = {}
        self._group_roles: dict[str, set[str]] = {}
        self._users: dict[str, set[str]] = {}
        self._members: dict[str, set[str]] = {}
        self._lock = threading.Lock()

    def _bump(self) -> None:
        self._version += 1

    def version(self) -> str:
        return str(self._version)

    def snapshot(self) -> RoleSnapshot:
        with self._lock:
            return build_snapshot(
                self.version(),
                list(self._roles.values()),
                list(self._groups.values()),
                {group_id: set(held) for group_id, held in self._group_roles.items()},
            )

    def user_roles(self, user_id: str) -> UserAssignment:
        with self._lock:
            groups = {group_id for group_id, members in self._members.items() if user_id in members}
            return UserAssignment(
                roles=frozenset(self._users.get(user_id, ())),
                groups=frozenset(groups),
            )

    def create_role(self, name: str, description: str = "") -> str:
        with self._lock:
            role_id = name
            if role_id not in self._roles:
                self._roles[role_id] = Role(id=role_id, name=name, description=description)
                self._bump()
            return role_id

    def update_role(self, role_id: str, *, name: str | None = None, description: str | None = None) -> None:
        with self._lock:
            role = self._roles.get(role_id)
            if role is None:
                raise KeyError(f"unknown role: {role_id!r}")
            self._roles[role_id] = Role(
                id=role.id,
                name=role.name if name is None else name,
                allow=role.allow,
                description=role.description if description is None else description,
            )
            self._bump()

    def delete_role(self, role_id: str) -> None:
        with self._lock:
            self._roles.pop(role_id, None)
            for roles in self._users.values():
                roles.discard(role_id)
            for roles in self._group_roles.values():
                roles.discard(role_id)
            self._bump()

    def set_role_skills(self, role_id: str, skills: Collection[str]) -> None:
        with self._lock:
            role = self._roles.get(role_id)
            if role is None:
                raise KeyError(f"unknown role: {role_id!r}")
            self._roles[role_id] = Role(
                id=role.id,
                name=role.name,
                allow=frozenset(str(skill) for skill in skills),
                description=role.description,
            )
            self._bump()

    def assign_user_role(self, user_id: str, role_id: str) -> None:
        with self._lock:
            if role_id not in self._roles:
                raise KeyError(f"unknown role: {role_id!r}")
            self._users.setdefault(user_id, set()).add(role_id)
            self._bump()

    def revoke_user_role(self, user_id: str, role_id: str) -> None:
        with self._lock:
            self._users.get(user_id, set()).discard(role_id)
            self._bump()

    def add_group(self, group: Group) -> None:
        with self._lock:
            self._groups[group.id] = group
            self._bump()

    def assign_group_role(self, group_id: str, role_id: str) -> None:
        with self._lock:
            self._group_roles.setdefault(group_id, set()).add(role_id)
            self._bump()

    def revoke_group_role(self, group_id: str, role_id: str) -> None:
        with self._lock:
            self._group_roles.get(group_id, set()).discard(role_id)
            self._bump()

    def add_member(self, group_id: str, user_id: str) -> None:
        with self._lock:
            self._members.setdefault(group_id, set()).add(user_id)
            self._bump()

    def groups(self) -> list[Group]:
        with self._lock:
            return list(self._groups.values())
