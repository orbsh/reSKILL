"""reSKILL's domain contracts — what a skill, a tool, a memory and an auth check are.

The mechanism these used to share (registry, dispatch, manifest, loader, event bus) is reflux's now
(ADR 0008); what is left here is the application's own vocabulary, which no framework should own.
The points themselves and their events live in `reskill.ext`.
"""

from __future__ import annotations

from .auth import AuthError, AuthRejected, AuthRequest, AuthResult
from .memory import (
    BlockAppendEvent,
    MemoryHandle,
    MemoryOpenEvent,
    MemorySessionEvent,
    TaskGateEvent,
)
from .skill import (
    SkillCatalogEvent,
    SkillExecuteEvent,
    SkillLoadEvent,
    SkillNotFound,
    SkillSelectEvent,
    SkillSpec,
)
from .tools import SystemPromptEvent, ToolsEvent, ToolSpec

__all__ = [
    "AuthError",
    "AuthRejected",
    "AuthRequest",
    "AuthResult",
    "BlockAppendEvent",
    "MemoryHandle",
    "MemoryOpenEvent",
    "MemorySessionEvent",
    "SkillCatalogEvent",
    "SkillExecuteEvent",
    "SkillLoadEvent",
    "SkillNotFound",
    "SkillSelectEvent",
    "SkillSpec",
    "SystemPromptEvent",
    "TaskGateEvent",
    "ToolSpec",
    "ToolsEvent",
]
