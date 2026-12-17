"""Glob matching for the filewatch extension.

Patterns match paths relative to the project root using POSIX separators. A pattern may match a
file itself, a directory with a trailing slash, or any ancestor directory, so `.reskill/**` and
`**/__pycache__/**` both prune whole subtrees.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Iterable

_CASE_FLAGS = re.IGNORECASE if os.name == "nt" else 0


def _translate(pattern: str) -> str:
    out = ["^"]
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if index + 1 < length and pattern[index + 1] == "*":
                index += 2
                if index < length and pattern[index] == "/":
                    index += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
            else:
                index += 1
                out.append("[^/]*")
        elif char == "?":
            index += 1
            out.append("[^/]")
        elif char == "[":
            end = index + 1
            if end < length and pattern[end] in ("!", "^"):
                end += 1
            if end < length and pattern[end] == "]":
                end += 1
            while end < length and pattern[end] != "]":
                end += 1
            if end >= length:
                out.append(re.escape(char))
                index += 1
            else:
                body = pattern[index + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                index = end + 1
        else:
            out.append(re.escape(char))
            index += 1
    out.append("$")
    return "".join(out)


class GlobMatcher:
    """A small glob matcher with gitwildmatch-like `**` semantics."""

    def __init__(self, patterns: Iterable[str] = ()) -> None:
        cleaned: list[str] = []
        for pattern in patterns:
            value = pattern.strip().replace("\\", "/")
            while value.startswith("./"):
                value = value[2:]
            value = value.lstrip("/")
            if value:
                cleaned.append(value)
        self.patterns = cleaned
        self._compiled = [re.compile(_translate(pattern), _CASE_FLAGS) for pattern in self.patterns]

    @staticmethod
    def _normalise(path: str) -> str:
        value = path.replace("\\", "/").strip()
        while value.startswith("./"):
            value = value[2:]
        return value.strip("/")

    def matches(self, path: str) -> bool:
        normalised = self._normalise(path)
        if not normalised:
            return False
        parts = normalised.split("/")
        candidates = [normalised]
        candidates.extend("/".join(parts[:depth]) for depth in range(1, len(parts)))
        for candidate in candidates:
            for regex in self._compiled:
                if regex.match(candidate) or regex.match(candidate + "/"):
                    return True
        return False

    def ignored(self, path: str) -> bool:
        return self.matches(path)
