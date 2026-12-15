"""Skill format plugins.

A skill directory is owned by exactly one format. The provider asks every registered format
`detect(directory)`; the one positive answer supplies `load(directory)`. Formats are deliberately
small: they do not know how a provider is discovered or where the skill directory came from.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from reskill.core.ext.skill import SkillSpec

__all__ = [
    "LoadedSkill",
    "SkillFormat",
    "SkillFormatConflictError",
    "SkillFormatError",
    "base_url_for",
]


def base_url_for(context: Any) -> str:
    """The deployment's public base URL for a skill subprocess.

    Prefer the connection's own `Host` / `X-Forwarded-Proto` (set into the turn metadata by the
    model), then the configured `skills.base_url`; empty when neither is known.
    """
    if context is not None:
        metadata = context.get("metadata") if isinstance(context, dict) else getattr(context, "metadata", None)
        if isinstance(metadata, dict):
            value = metadata.get("base_url")
            if isinstance(value, str) and value:
                return value.rstrip("/")
    try:
        from reskill.core.config import settings as core_settings

        configured = core_settings.skills.base_url
    except Exception:  # noqa: BLE001 - a unit test may execute a format without settings
        configured = None
    return str(configured).rstrip("/") if configured else ""


class SkillFormatError(Exception):
    """A directory cannot be classified or loaded as a skill."""


class SkillFormatConflictError(SkillFormatError):
    """More than one format claimed the same directory."""


class LoadedSkill(Protocol):
    """One loaded skill, independent of its source format."""

    spec: SkillSpec
    directory: Path
    instructions: str

    def read(self, kind: str, path: str | None = None) -> str: ...

    async def execute(
        self,
        *,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
    ) -> dict[str, Any]: ...


class SkillFormat(Protocol):
    """A plugin that owns one directory layout."""

    name: str

    def detect(self, directory: Path) -> bool: ...

    def load(self, directory: Path, *, api: Any = None) -> LoadedSkill: ...
