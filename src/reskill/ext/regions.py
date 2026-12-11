"""The regions a component claims in the layout.

A region is not a reflux concept: the layout owns the frame, and an extension only says which area of
it its island belongs in (`api.region("left", key="channel")`). The layout reads this table while it
draws.

Keyed by app, not by module: two apps in one process (a test asking for several) must not see each
other's regions. That is the one thing the old `HOST.regions` list could not do.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = ["AREAS", "Region", "claim", "regions", "reset"]

AREAS = ("nav", "status", "profile", "notification", "left", "center", "right")


@dataclass(frozen=True, slots=True)
class Region:
    """One island placed in a layout area."""

    area: str
    key: str | None
    fn: Callable[..., Any]


_TABLE: weakref.WeakKeyDictionary[Any, list[Region]] = weakref.WeakKeyDictionary()


def claim(app: Any, *, area: str, key: str | None = None) -> Callable[[Callable], Callable]:
    """Say which area a component belongs in; `key` names it for the layout's placement."""
    if area not in AREAS:
        raise ValueError(f"unknown layout region: {area!r}")

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        _TABLE.setdefault(app, []).append(Region(area=area, key=key, fn=fn))
        return fn

    return decorator


def regions(app: Any) -> tuple[Region, ...]:
    """Every region claimed on `app`, in the order the extensions claimed them."""
    return tuple(_TABLE.get(app, ()))


def reset(app: Any) -> None:
    """Drop one app's regions (tests that rebuild the same app)."""
    _TABLE.pop(app, None)
