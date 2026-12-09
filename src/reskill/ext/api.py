"""The API an extension receives from the reSKILL host.

It is the local `ExtensionAPI` plus the host contributions: pages, islands, uplinks, the shell
frame, and the login seam. No app exists while extensions load, so these calls only record what the
extension wants; `Contributions.apply` mounts them once `build_app` has created the reflux app.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from reskill.core.ext.api import ExtensionAPI
from reskill.skills.registry import register_skill_format

from .contributions import AuthGate, Contributions, Island, Page, Region, Shell, Uplink

__all__ = ["ReskillAPI"]


class ReskillAPI(ExtensionAPI):
    """Extension hooks/events/config plus reSKILL's declarative host surface."""

    def __init__(
        self,
        *,
        name: str,
        namespace: str,
        directory: Path,
        settings: Any,
        raw_config: dict[str, Any],
        contributions: Contributions,
    ) -> None:
        super().__init__(
            name=name,
            namespace=namespace,
            directory=directory,
            settings=settings,
            raw_config=raw_config,
        )
        self.contributions = contributions

    def page(
        self,
        path: str,
        *,
        title: str | None = None,
        auth: bool = False,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Declare a page; mounted with `app.page(...)` after the app exists."""

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.contributions.pages.append(Page(path=path, fn=fn, title=title, auth=auth))
            return fn

        return decorator

    def island(
        self,
        name: str | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Declare an island; the function still gets `@app.island` at mount time."""
        if callable(name):  # bare `@api.island`
            fn = name
            self.contributions.islands.append(Island(name=None, fn=fn))
            return fn

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.contributions.islands.append(Island(name=name, fn=fn))
            return fn

        return decorator

    def uplink(
        self,
        name: str,
        *,
        auth: bool = False,
        slot: bool = True,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Declare an uplink or a lifecycle handler (`slot=False` for `disconnect`)."""

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.contributions.uplinks.append(Uplink(name=name, fn=fn, auth=auth, slot=slot))
            return fn

        return decorator

    def region(
        self,
        area: str,
        *,
        key: str | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Place an island in a layout region.

        The header has `nav` (left), `status` (center), `profile` (right), and `notification`
        (the configured notification layer). The body has `left`, `center`, and `right`.
        The layout extension owns the shell; a region contribution is only the island. Regions are
        appended by the layout, never written into another extension's slot with `set`.
        """
        if area not in {"nav", "status", "profile", "notification", "left", "center", "right"}:
            raise ValueError(f"unknown layout region: {area!r}")

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.contributions.regions.append(Region(area=area, key=key, fn=fn))
            return fn

        return decorator

    def skill_format(self, fmt: Any) -> None:
        """Register a skill format plugin (`detect` + `load`) for the shared provider."""
        register_skill_format(fmt)

    def shell(
        self,
        fn: Callable[..., Any] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Claim reflux's shell seam; only one extension may provide the frame around pages."""

        def add(func: Callable[..., Any]) -> Callable[..., Any]:
            self.contributions.shells.append(Shell(fn=func))
            return func

        if fn is None:
            return add
        return add(fn)

    def login(
        self,
        verify: Callable[..., Any] | None = None,
        *,
        view: Callable[..., Any] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Claim the reflux login seam; `view` supplies the login surface."""

        def add(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.contributions.auth.append(AuthGate(verify=fn, view=view))
            return fn

        if verify is None:
            return add
        return add(verify)
