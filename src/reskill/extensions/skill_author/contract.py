"""Storage contract for user-generated skills (ADR 0011).

The upper layers (authoring tools, providers) see only this protocol. A file root and a database
are peer implementations; every operation is scoped by owner_id and the bundle carries relative
file content, never host paths.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from reflux.points import Group, Point

__all__ = [
    "SkillBundle",
    "SkillChange",
    "SkillSummary",
    "UserSkillHook",
    "UserSkillStore",
    "UserSkillStorePoint",
]


@dataclass(frozen=True)
class SkillSummary:
    name: str
    description: str
    revision: int
    updated_at: float
    format: str = "classic"


@dataclass(frozen=True)
class SkillBundle:
    name: str
    description: str
    files: Mapping[str, bytes | str]


@dataclass(frozen=True)
class SkillChange:
    owner_id: str
    name: str
    kind: Literal["created", "updated", "deleted"]
    revision: int


class UserSkillStore(Protocol):
    def list(self, owner_id: str) -> list[SkillSummary]: ...
    def get(self, owner_id: str, name: str) -> SkillBundle | None: ...
    def put(self, owner_id: str, name: str, bundle: SkillBundle) -> SkillSummary: ...
    def delete(self, owner_id: str, name: str) -> bool: ...
    def revision(self, owner_id: str) -> int: ...
    def subscribe(self, listener: Callable[[SkillChange], None]) -> Callable[[], None]: ...


class UserSkillStorePoint(Point):
    """`() -> UserSkillStore` — the selected personal-skill backend; first registration wins."""

    mode = "first"


class UserSkillHook(Group):
    store: UserSkillStorePoint
