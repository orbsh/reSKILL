"""The format registry.

Formats are loaded before the provider scans. Built-ins live in `classic` and `python`; another
extension can add a format with `api.skill_format(...)` during its `register(api)` call.
"""

from __future__ import annotations

from .base import SkillFormat, SkillFormatConflictError

__all__ = ["available_formats", "detect_format", "register_skill_format", "reset_skill_formats"]

_formats: list[SkillFormat] = []


def register_skill_format(fmt: SkillFormat) -> None:
    """Register a format; a format of the same name is replaced in place.

    The table is per process, not per app: rebuilding the app, or a project format that overrides a
    built-in of the same name, registers again — and the last one wins. Order is kept, because
    detection asks formats in registration order.
    """
    for index, existing in enumerate(_formats):
        if existing.name == fmt.name:
            _formats[index] = fmt
            return
    _formats.append(fmt)


def available_formats() -> tuple[SkillFormat, ...]:
    return tuple(_formats)


def detect_format(directory, formats: tuple[SkillFormat, ...] | None = None) -> SkillFormat | None:
    """Return the single format that claims `directory`, or None."""
    matches = [fmt for fmt in (formats if formats is not None else _formats) if fmt.detect(directory)]
    if not matches:
        return None
    if len(matches) > 1:
        names = ", ".join(fmt.name for fmt in matches)
        raise SkillFormatConflictError(f"{directory}: more than one skill format claimed it: {names}")
    return matches[0]


def reset_skill_formats() -> None:
    """Drop registrations (tests that reload extensions)."""
    _formats.clear()
