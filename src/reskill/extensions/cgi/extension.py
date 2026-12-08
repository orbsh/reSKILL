"""Register the CGI/PHP skill format.

This is a format-only extension: it contributes `CGISkillFormat` to the shared skill-format registry
and nothing else. Enable it before a provider (`skills` or `skills_tree`) so the provider sees the
format when it scans its roots.

The supported entrypoint is `skill.php`; `entry` is configurable for future formats but remains
`skill.php` in the built-in config.
"""

from __future__ import annotations

from pydantic import BaseModel

from reskill.extensions.cgi.format import CGISkillFormat


class CGIConfig(BaseModel):
    """CGI format config; `[extension.cgi]` overrides the `ext.toml` default."""

    entry: str = "skill.php"


def register(api) -> None:
    config = api.config(CGIConfig)
    if config.entry != "skill.php":
        raise ValueError("cgi currently supports only skill.php")
    api.skill_format(CGISkillFormat(entry=config.entry))
