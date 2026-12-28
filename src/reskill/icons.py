"""Small self-drawn SVG icons for reSKILL's action buttons.

Fluxen's `svg` node carries `path` children whose `d` comes from the path node's default source;
the paths below live in a 16px box (the SVG has no viewBox attribute) and inherit `currentColor`
through `reskill.css` (`.rx-icon .path`). Keep them minimal line drawings; no glyph fonts or emoji
in product buttons.
"""

from __future__ import annotations

from reflux.sdk import h
from reflux.sdk.types import Accrete

__all__ = ["icon"]

_PATHS: dict[str, list[str]] = {
    "kebab": ["M8 3.4h.01M8 8h.01M8 12.6h.01"],
    "plus": ["M8 3v10M3 8h10"],
    "check": ["M3 8.3l3.1 3.1L13 4.6"],
    "close": ["M4 4l8 8M12 4l-8 8"],
    "copy": [
        "M6 3.5h6A1.5 1.5 0 0 1 13.5 5v6A1.5 1.5 0 0 1 12 12.5H6A1.5 1.5 0 0 1 4.5 11V5A1.5 1.5 0 0 1 6 3.5z",
        "M4.5 5.5H3A1 1 0 0 0 2 6.5V12a1 1 0 0 0 1 1h5.5a1 1 0 0 0 1-1v-1.5",
    ],
    "stop": ["M4.5 4.5h7v7h-7z"],
    "thumb_up": [
        "M9.33 6.2V3.4a1.8 1.8 0 0 0-1.8-1.8L4.9 7.3v7.1h7.2a1.3 1.3 0 0 0 1.3-1.1"
        "l.9-6a1.3 1.3 0 0 0-1.3-1.1z",
        "M4.9 14.4H3.1a1.2 1.2 0 0 1-1.2-1.2V8.6a1.2 1.2 0 0 1 1.2-1.2h1.8",
    ],
    "comment": ["M13.6 7.6a5.6 5.6 0 0 1-8.2 5L2.4 13.6l1-3.4A5.6 5.6 0 1 1 13.6 7.6z"],
}


def icon(name: str, classes: list[str] | None = None) -> Accrete:
    """One inline SVG icon (`name` from `_PATHS`); `thumb_down` mirrors `thumb_up`."""
    base = "thumb_up" if name == "thumb_down" else name
    if base not in _PATHS:
        raise ValueError(f"unknown icon: {name!r}")
    extra = list(classes or [])
    if name == "thumb_down":
        extra.append("rx-icon-down")
    return h.svg(
        *[h.path(d) for d in _PATHS[base]],
        classes=["rx-icon", f"rx-icon-{name}", *extra],
        width="16px",
        height="16px",
    )
