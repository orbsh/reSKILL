"""The built-in layout: a three-part header over a left / center / right body.

The layout owns the shell so pages and features do not each invent a frame. Regions are the one
extension seam:

- `api.region("nav", key="...")` — the left navigation zone of the header;
- `api.region("status", key="...")` — the center status / notification zone;
- `api.region("profile", key="...")` — the right profile / configuration zone;
- `api.region("notification", key="...")` — a notification-layer contribution, placed either
  inside the header's status zone or in a floating layer (see `notification_position`);
- `api.region("left", ...)`, `"center"`, `"right"` — islands inside the single body card.

The body is one card, not a set of parallel panels: all regions and the page share the card's
surface; the history column is an inset region inside it, never a sibling card. The page itself
stays in reflux's `routes` slot in the centre column. The layout never writes a page's slot; it
only reads it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel
from reflux import AUTH_OPEN_SLOT, AUTH_SLOT, ROUTES_SLOT, TOKEN_SLOT, Context
from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.ext.regions import regions as claimed

from .activity import activity_region

__all__ = ["LayoutConfig", "shell"]

AREAS = ("nav", "status", "profile", "notification", "left", "center", "right")
HEADER_AREAS = ("nav", "status", "profile")


class LayoutConfig(BaseModel):
    """The layout's own choices; regions stay in extensions."""

    notification_position: Literal["floating", "header"] = "floating"
    # Whether a click on the login layer's mask may clear the `auth` slot and close the surface.
    # False by default: the login is a gate, and a stray click on the dimmed page must not make
    # the required door disappear; deployments that want a cancellable login opt in.
    login_dismiss: bool = False


CONFIG = LayoutConfig()


def _claimed(ctx: Context) -> tuple[Any, ...]:
    """The regions this app's extensions claimed, in claim order (the table is per app)."""
    return claimed(ctx.app)


def _component(ctx: Context, region: Any) -> Accrete:
    key = region.key or f"region-{getattr(region.fn, '__name__', 'island')}"
    return ctx.island(region.fn, key=key, path="layout")


def _zone(ctx: Context, area: str, extra: tuple[Accrete, ...] = ()) -> Accrete:
    """One header zone: a row of its contributions, side by side.

    `horizontal` says the row; the gap is the `zone` class token. It cannot ride on `grid`: a frame that
    declares `grid` is laid out as a grid and drops the row direction (`fluxen` frame.rs: an
    attribute that asks for a grid and one that asks for a row cannot both be honoured), so a zone
    written as `grid={"gap": ...}` stacks its entries in a single column — a header that grows
    downwards like a phone menu.
    """
    nodes = [_component(ctx, region) for region in _claimed(ctx) if region.area == area]
    nodes.extend(extra)
    return h.frame(*nodes, id=f"layout-{area}", horizontal=True, variant="zone")


def _notification_nodes(ctx: Context) -> list[Accrete]:
    return [_component(ctx, region) for region in _claimed(ctx) if region.area == "notification"]


def _nav_chat(scope: Any, props: dict[str, Any]) -> Accrete:
    return h.link("对话", href="/chat", id="nav-chat", classes="is-hover-wash")


def _nav_settings(scope: Any, props: dict[str, Any]) -> Accrete:
    return h.link("设置", href="/settings", id="nav-settings", classes="is-hover-wash")


def _region(ctx: Context, area: str) -> Accrete:
    nodes = [_component(ctx, region) for region in _claimed(ctx) if region.area == area]
    return h.tiles(
        *nodes,
        id=f"layout-{area}",
        slot={'value': ctx.slot(f"layout.{area}")},
    )


def _header(ctx: Context) -> tuple[Accrete, Accrete | None]:
    """The header is one row with three zones; the notification layer has a configured home."""
    notifications = _notification_nodes(ctx)
    in_header = CONFIG.notification_position == "header"
    header = h.frame(
        _zone(ctx, "nav"),
        _zone(ctx, "status", tuple(notifications) if in_header else ()),
        _zone(ctx, "profile"),
        id="layout-header",
        grid={"grid-template-columns": "auto 1fr auto", "gap": "8px"},
        variant="nav-bar",
    )
    if not notifications or in_header:
        return header, None
    # A floating layer is a sibling of the shell, not another grid row: `position: fixed` takes it
    # out of flow, so it can sit above the page without changing the header or body geometry.
    overlay = h.frame(
        *notifications,
        id="layout-notifications",
        variant="notice-layer",
    )
    return header, overlay


async def shell(ctx: Context) -> Accrete:
    """The frame around every page: a three-zone header and one body card.

    The shell is drawn with the same tree for every user. Shell-buffered slot writes (page options,
    the channel list) are emitted by reflux as seed frames after the structure frame, so they never
    make a `pure` structure frame differ between users.
    """
    # Settings owns the page-options slot, not the shell. Seed it here so its first write is
    # buffered with the shell draw and reflux emits it as a seed frame right after the structure.
    try:
        from reskill.extensions.settings.page import seed

        seed(ctx)
    except ImportError:
        pass

    centre_parts = [_component(ctx, region) for region in _claimed(ctx) if region.area == "center"]
    # The page routes take the last track; only reserve auto rows when a centre island actually
    # exists. Without one, a single auto first row put the routes there and let a scrollable page
    # (whose intrinsic height is zero) collapse that row to nothing.
    centre_rows = " ".join(["auto"] * len(centre_parts) + ["minmax(0, 1fr)"])
    center = h.frame(
        *centre_parts,
        h.frame(
            id=ROUTES_SLOT,
            grid={"grid-template-rows": "minmax(0, 1fr)", "height": "100%", "min-height": "0"},
            slot={'value': ctx.slot(ROUTES_SLOT)},
        ),
        id="layout-center",
        grid={"grid-template-rows": centre_rows, "gap": "6px", "height": "100%", "min-height": "0"},
    )
    body = h.frame(
        _region(ctx, "left"),
        center,
        _region(ctx, "right"),
        id="layout-body",
        variant="body",
        grid={
            "grid-template-columns": "auto minmax(0, 1fr) auto",
            "grid-template-rows": "minmax(0, 1fr)",
            "gap": "0",
            "height": "100%",
            "min-height": "0",
        },
    )
    header, overlay = _header(ctx)
    # The login surface is reflux's to draw and the page's to place (`AUTH_SLOT`). It is a MODAL:
    # a `frame` at `place="viewport"` whose explicit `open` reads reflux's reserved boolean slot
    # (`AUTH_OPEN_SLOT`) while its body reads the surface from `AUTH_SLOT` — true = shown,
    # false/empty = hidden — so the renderer draws the fixed full-viewport layer and its mask, and
    # opening it moves nothing (a fixed element is out of flow and takes no grid track). It is a
    # sibling of header and body at the shell root, so a page turn does not dismiss it. It is NOT
    # dismissible by default (`login_dismiss = false`): the login is a gate, and a mask click must
    # not clear the `auth` slot out from under it; `[extension.layout] login_dismiss = true` opts
    # into mask dismissal.
    #
    # `auth` holds the surface only: the credential marker has its own slot (`TOKEN_SLOT`), and
    # reading it in a `display: contents` frame keeps it out of the shell's grid entirely.
    auth = h.frame(
        h.frame(id="layout-auth", slot={'value': ctx.slot(AUTH_SLOT)}),
        id="layout-auth-layer",
        place="viewport",
        dismiss=CONFIG.login_dismiss,
        slot={'open': ctx.slot(AUTH_OPEN_SLOT)},
    )
    token = h.frame(id="layout-token", variant="contents", slot={'value': ctx.slot(TOKEN_SLOT)})
    children = [header, body, auth, token]
    if overlay is not None:
        children.append(overlay)
    tree = h.frame(
        *children,
        id="layout-shell",
        grid={"grid-template-rows": "auto minmax(0, 1fr)", "height": "100vh", "gap": "8px"},
    )
    # Region components may use closure sinks. The shell is not a page, so name its landings here
    # under a namespace the page turn will not clear.
    return ctx.name_landings(tree, path="layout")


def register(api) -> None:
    global CONFIG

    CONFIG = api.config(LayoutConfig)
    api.region("nav", key="chat")(_nav_chat)
    api.region("profile", key="settings")(_nav_settings)
    api.region("status", key="activity")(activity_region)
    api.shell(shell)
