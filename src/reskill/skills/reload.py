"""Targeted skill reload helpers shared by the flat and tree providers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from reskill.hooks import FileChange

from .base import SkillFormatConflictError
from .registry import detect_format


def absolute_change(change: FileChange, project_root: Path | None = None) -> Path:
    """Resolve a project-root-relative change path (POSIX form) against the project root."""
    base = (project_root or Path.cwd()).resolve()
    return (base / change.path).resolve(strict=False)


def owned_root(path: Path, roots: Iterable[str | Path]) -> Path | None:
    """The deepest configured root containing `path`, if any."""
    matches = []
    for raw in roots:
        root = Path(raw).expanduser().resolve()
        if path == root or root in path.parents:
            matches.append(root)
    return max(matches, key=lambda item: len(item.parts)) if matches else None


def nearest_skill_dir(
    path: Path,
    root: Path,
    known: set[Path],
    formats: tuple[Any, ...],
) -> Path | None:
    """The nearest skill directory a changed path belongs to, or a newly detected skill directory.

    Walk from the changed path upward and stop at the first known skill directory or the first
    directory whose registered format detects it. Stopping at the nearest match keeps a change in a
    nested skill from reloading every skill that happens to be its ancestor.
    """
    if path in known:
        return path
    current = path if path.is_dir() else path.parent
    while True:
        if current in known:
            return current
        if current.is_dir():
            try:
                if detect_format(current, formats) is not None:
                    return current
            except SkillFormatConflictError:
                return current
        if current == root or current.parent == current:
            return None
        current = current.parent


def load_skill(
    directory: Path,
    fmt: Any,
    *,
    api: Any = None,
    previous: Any = None,
) -> Any:
    """Load one skill, atomically replacing the islands registered by its previous version."""
    app = getattr(api, "app", None) if api is not None else None
    old_islands: dict[str, Any] = {}
    before: set[str] = set()
    if app is not None and previous is not None:
        names = getattr(previous, "islands", None)
        if not isinstance(names, dict):
            spec = getattr(previous, "spec", None)
            metadata = getattr(spec, "metadata", {}) if spec is not None else {}
            names = {name: None for name in metadata.get("islands", [])}
        before = set(app.islands)
        for name in names:
            component = app.islands.pop(name, None)
            if component is not None:
                old_islands[name] = component
    try:
        return fmt.load(directory, api=api)
    except Exception:
        if app is not None:
            for name in list(app.islands):
                if name not in before and name not in old_islands:
                    app.islands.pop(name, None)
            app.islands.update(old_islands)
        raise
