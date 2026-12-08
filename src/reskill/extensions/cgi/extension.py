"""Register the CGI/PHP skill format.

This is a format-only extension: it contributes `CGISkillFormat` to the shared skill-format registry
and nothing else. Enable it before a provider (`skills` or `skills_tree`) so the provider sees the
format when it scans its roots.
"""

from __future__ import annotations

from reskill.extensions.cgi.format import CGISkillFormat


def register(api) -> None:
    api.skill_format(CGISkillFormat())
