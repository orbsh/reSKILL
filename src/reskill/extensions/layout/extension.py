"""The built-in layout: a navigation bar and a left / center / right body.

The layout owns the shell so pages and features do not each invent a frame. Regions are the one
extension seam:

- `api.region("nav", key="...")(component)` — an island in the top navigation;
- `api.region("left", ...)`, `"center"`, `"right"` — islands in the body columns.

The body columns are `tiles` slots (`layout.left`, `layout.center`, `layout.right`): a feature may
append another island later without replacing the ones already there. Empty `tiles` nodes take no
space; region contributions are static children of the same region, so an empty region is invisible.

The page itself stays in reflux's `routes` slot in the center column. The layout never writes a
page's slot; it only reads it.
"""

from __future__ import annotations

from typing import Any

from reflux import ROUTES_SLOT, Context
from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.ext.contributions import HOST

__all__ = ["shell"]

AREAS = ("nav", "left", "center", "right")


def _component(ctx: Context, region: Any) -> Accrete:
    key = region.key or f"region-{getattr(region.fn, '__name__', 'island')}"
    return ctx.island(region.fn, key=key, path="layout")


def _nav(ctx: Context) -> Accrete:
    nodes = [_component(ctx, region) for region in HOST.regions if region.area == "nav"]
    return h.frame(*nodes, id="layout-nav", horizontal=True, grid={"gap": "8px"})


def _region(ctx: Context, area: str) -> Accrete:
    nodes = [_component(ctx, region) for region in HOST.regions if region.area == area]
    return h.tiles(
        *nodes,
        source=ctx.slot(f"layout.{area}"),
        id=f"layout-{area}",
    )


def _nav_chat(scope: Any, props: dict[str, Any]) -> Accrete:
    ctx = scope.ctx
    return h.loom(
        h.button("对话"),
        sink=lambda _value: ctx.go("/chat"),
        submit=["button"],
        id="nav-chat",
    )


def _nav_settings(scope: Any, props: dict[str, Any]) -> Accrete:
    ctx = scope.ctx
    return h.loom(
        h.button("设置"),
        sink=lambda _value: ctx.go("/settings"),
        submit=["button"],
        id="nav-settings",
    )


def shell(ctx: Context) -> Accrete:
    """The frame around every page: nav on top, three body columns, empty regions collapsed."""
    # Settings owns the page-options slot, not the shell. Seed it before the shell frame is built so
    # its members reach the client before the tree that reads them.
    try:
        from reskill.extensions.settings.page import seed

        seed(ctx)
    except ImportError:
        pass

    center = h.frame(
        *[_component(ctx, region) for region in HOST.regions if region.area == "center"],
        h.frame(source=ctx.slot(ROUTES_SLOT), id=ROUTES_SLOT),
        id="layout-center",
        grid={"grid-template-rows": "auto 1fr", "gap": "8px", "height": "100%"},
    )
    body = h.frame(
        _region(ctx, "left"),
        center,
        _region(ctx, "right"),
        id="layout-body",
        grid={"grid-template-columns": "auto 1fr auto", "gap": "12px", "height": "100%"},
    )
    tree = h.frame(
        _nav(ctx),
        body,
        id="layout-shell",
        grid={"grid-template-rows": "auto 1fr", "height": "100vh", "gap": "8px"},
    )
    # Region components may use closure sinks. The shell is not a page, so name its landings here
    # under a namespace the page turn will not clear.
    return ctx.name_landings(tree, path="layout")


def register(api) -> None:
    api.region("nav", key="chat")(_nav_chat)
    api.region("nav", key="settings")(_nav_settings)
    api.shell(shell)
