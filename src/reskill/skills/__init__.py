"""Skill formats, discovery and export.

The built-in `reskill/extensions/skills` extension is the wiring layer; this package contains the reusable
provider and formats so a CLI or a test can load skills without starting reflux.
"""

from __future__ import annotations

from .access import SkillPermissionStore, visible_names
from .base import LoadedSkill, SkillFormat, SkillFormatConflictError, SkillFormatError
from .classic import ClassicSkill, ClassicSkillFormat
from .context import SkillCtx
from .export import export_python_skill
from .markers import CGI_MARKERS
from .provider import SkillsProvider
from .python import PythonSkill, PythonSkillFormat, Skill, entry, island
from .registry import (
    available_formats,
    detect_format,
    register_skill_format,
    reset_skill_formats,
)
from .runtime import ask, show_chart, show_image, show_table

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
    "SkillPermissionStore",
    "SkillsProvider",
    "available_formats",
    "ask",
    "detect_format",
    "entry",
    "export_python_skill",
    "island",
    "register_skill_format",
    "reset_skill_formats",
    "show_chart",
    "show_image",
    "show_table",
    "visible_names",
]
