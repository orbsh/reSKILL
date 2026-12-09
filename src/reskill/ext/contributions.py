"""What an extension can add to the reSKILL host.

The extension API already carries hooks, events and config. This layer adds the host
contributions that only exist in reSKILL: a page, an island, an uplink, the frame around pages, and
the login seam. Contributions are collected while extensions load, then applied to the reflux app in
load order.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "AuthGate",
    "Contributions",
    "HOST",
    "Island",
    "Page",
    "Region",
    "Shell",
    "Uplink",
    "reset_host",
]

Verify = Callable[[Any, dict[str, Any], str], Awaitable[tuple]]
View = Callable[[Any, str], Any]


@dataclass(frozen=True, slots=True)
class Page:
    path: str
    fn: Callable[..., Any]
    title: str | None = None
    auth: bool = False


@dataclass(frozen=True, slots=True)
class Shell:
    fn: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class Island:
    name: str | None
    fn: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class Region:
    """One island placed in a layout area: header `nav` / `status` / `profile` / `notification`, body `left` / `center` / `right`."""

    area: str
    key: str | None
    fn: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class Uplink:
    name: str
    fn: Callable[..., Any]
    auth: bool = False
    slot: bool = True


@dataclass(frozen=True, slots=True)
class AuthGate:
    verify: Verify
    view: View | None = None


@dataclass
class Contributions:
    """Everything loaded extensions contributed to this host."""

    pages: list[Page] = field(default_factory=list)
    islands: list[Island] = field(default_factory=list)
    regions: list[Region] = field(default_factory=list)
    uplinks: list[Uplink] = field(default_factory=list)
    auth: list[AuthGate] = field(default_factory=list)
    shells: list[Shell] = field(default_factory=list)

    def apply(self, app: Any, *, auth: bool = True, auth_flow: Any = None) -> None:
        """Apply contributions to a freshly created reflux app.

        `auth=False` is the test/anonymous switch: it disables the gate on contributed pages and
        uplinks and skips the login seam. A deployment that needs auth leaves it true.
        """
        for island in self.islands:
            if island.name is None:
                app.island()(island.fn)
            else:
                app.island(island.name)(island.fn)

        for region in self.regions:
            app.island()(region.fn)

        for page in self.pages:
            app.page(page.path, title=page.title, auth=auth and page.auth)(page.fn)

        if len(self.shells) > 1:
            names = ", ".join(fn.__module__ for fn in (shell.fn for shell in self.shells))
            raise ValueError(f"more than one extension claimed the shell seam: {names}")
        if self.shells:
            app.hooks.shell()(self.shells[0].fn)

        for uplink in self.uplinks:
            target = app.slot / uplink.name if uplink.slot else uplink.name
            app.on(target, uplink.fn, auth=auth and uplink.auth)

        if not auth or not self.auth:
            return
        if len(self.auth) > 1:
            names = ", ".join(fn.__module__ for fn in (gate.verify for gate in self.auth))
            raise ValueError(f"more than one extension claimed the login seam: {names}")
        gate = self.auth[0]
        verify = auth_flow.verify if auth_flow is not None else gate.verify
        view = gate.view

        @app.hooks.login()
        async def login(ctx: Any, credentials: dict[str, Any], mode: str) -> tuple:
            return await verify(ctx, credentials, mode)

        if view is not None:
            @app.hooks.login_request()
            def login_request(ctx: Any, state: str) -> Any:
                return view(ctx, state)


HOST = Contributions()


def reset_host() -> None:
    """Drop collected contributions (tests that reload extensions)."""
    HOST.pages.clear()
    HOST.islands.clear()
    HOST.regions.clear()
    HOST.uplinks.clear()
    HOST.auth.clear()
    HOST.shells.clear()
