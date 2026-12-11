"""reSKILL's domain contracts — what a skill, a tool, a memory and an auth check are.

The mechanism these used to share (registry, dispatch, manifest, loader, event bus) is reflux's now
(ADR 0008); what is left here is the application's own vocabulary, which no framework should own.
The points themselves live in `reskill.hooks`, and their handlers take the caller's positional
arguments — no event dataclass sits between the two.
"""

from __future__ import annotations

from .auth import AuthError, AuthRejected, AuthRequest, AuthResult
from .memory import BlockAppendEvent, MemoryHandle, MemorySessionEvent
from .skill import SkillNotFound, SkillSpec
from .tools import ToolSpec

__all__ = [
    "AuthError",
    "AuthRejected",
    "AuthRequest",
    "AuthResult",
    "BlockAppendEvent",
    "MemoryHandle",
    "MemorySessionEvent",
    "SkillNotFound",
    "SkillSpec",
    "ToolSpec",
]
