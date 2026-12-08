"""Skill formats, discovery and export.

The built-in `reskill/extensions/skills` extension is the wiring layer; this package contains the reusable
provider and formats so a CLI or a test can load skills without starting reflux.
"""

from __future__ import annotations

from .base import LoadedSkill, SkillFormat, SkillFormatConflictError, SkillFormatError
from .classic import ClassicSkill, ClassicSkillFormat
from .context import SkillCtx
from .export import export_python_skill
from .markers import CGI_MARKERS
from .provider import SkillsProvider
from .python import PythonSkill, PythonSkillFormat, Skill, entry, expose, island, skill
from .registry import (
    available_formats,
    detect_format,
    register_skill_format,
    reset_skill_formats,
)
from .runtime import ask

__all__ = [
    "CGI_MARKERS",
    "ClassicSkill",
    "ClassicSkillFormat",
    "LoadedSkill",
    "PythonSkill",
    "PythonSkillFormat",
    "SkillCtx",
    "SkillFormat",
    "SkillFormatConflictError",
    "SkillFormatError",
    "Skill",
    "SkillsProvider",
    "entry",
    "available_formats",
    "ask",
    "detect_format",
    "export_python_skill",
    "expose",
    "island",
    "skill",
    "register_skill_format",
    "reset_skill_formats",
]
