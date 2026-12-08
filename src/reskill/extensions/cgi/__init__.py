"""CGI/PHP skill format extension.

The format implementation lives here, not in the `skills` provider extension: enabling a new format
must not require editing an existing provider. Enable `cgi` before `skills` or `skills_tree` so the
provider sees the format when it scans directories.
"""

from __future__ import annotations

from reskill.extensions.cgi.format import CGISkill, CGISkillFormat

__all__ = ["CGISkill", "CGISkillFormat"]
