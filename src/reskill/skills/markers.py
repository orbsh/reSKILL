"""Shared skill-directory markers.

Format implementations live in their owning extensions; providers and the classic format need to
recognize a CGI/PHP entrypoint without importing the optional CGI extension.
"""

from __future__ import annotations

CGI_MARKERS = ("skill.cgi", "index.cgi", "skill.php", "index.php")
