"""The layout's header is one row with three zones, and its notification layer has one home.

Regions are the layout's own registry (ADR 0008 §3: they are not a reflux concept), keyed by app — so
a test claims them on a fresh app and nothing leaks into the next case.
"""

from __future__ import annotations

import asyncio
import unittest
from typing import Any
from unittest import mock

from reflux import AUTH_OPEN_SLOT, TOKEN_SLOT
from reflux.sdk import Source, h

from reskill.ext import regions
from reskill.extensions.layout import extension as layout
from tests.fakes import all_ids
from tests.harness import fresh_app


class _Ctx:
    """Only the two things the header consumes: a delivery, and the app behind it."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def island(self, fn: Any, *, key: str | None = None, path: str | None = None) -> Any:
        return h.frame(id=key or getattr(fn, "__name__", "island"))


def _notice(scope: Any, props: dict[str, Any]) -> Any:
    return h.text("notice")


def _ids(node: Any) -> list[str]:
    return all_ids(node.model_dump(mode="json", by_alias=True, exclude_none=True))


def _find(node: Any, wanted: str) -> dict[str, Any] | None:
    """The dumped node carrying `id == wanted`, wherever it sits in the tree."""
    if isinstance(node, dict):
        if node.get("id") == wanted:
            return node
        for value in node.values():
            found = _find(value, wanted)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find(value, wanted)
            if found is not None:
                return found
    return None


class TestHeader(unittest.TestCase):
    def setUp(self) -> None:
        self.app = fresh_app()
        self.config = layout.CONFIG
        for area in ("nav", "status", "profile"):
            regions.claim(self.app, area=area, key=area)(_notice)

    def tearDown(self) -> None:
        regions.reset(self.app)
        layout.CONFIG = self.config

    def test_the_header_has_left_center_and_right_zones(self) -> None:
        header, overlay = layout._header(_Ctx(self.app))
        ids = _ids(header)
        self.assertIn("layout-header", ids)
        self.assertIn("layout-nav", ids)
        self.assertIn("layout-status", ids)
        self.assertIn("layout-profile", ids)
        self.assertIsNone(overlay)

    def test_each_zone_is_a_row_of_its_entries(self) -> None:
        """A zone declares a row, not a grid.

        `grid` and `horizontal` cannot both be honoured — a frame with a `grid` attribute is laid
        out as a grid and its entries fall into one column — so a zone that used `grid` for its
        gap stacked the navigation vertically. The header is one row: two zones on the left, one
        on the right, and every entry inside a zone beside its neighbour.
        """
        header, _ = layout._header(_Ctx(self.app))
        tree = header.model_dump(mode="json", by_alias=True, exclude_none=True)
        for zone in ("layout-nav", "layout-status", "layout-profile"):
            node = _find(tree, zone)
            assert node is not None, f"{zone} is missing"
            attrs = node.get("attrs") or {}
            self.assertNotIn("grid", attrs, f"{zone} is a grid, so its entries stack in one column")
            self.assertIs(attrs.get("horizontal"), True, f"{zone} is not a row")

    def test_header_nav_links_carry_the_hover_wash_trait(self) -> None:
        for factory, node_id in ((layout._nav_chat, "nav-chat"), (layout._nav_settings, "nav-settings")):
            node = factory(None, {})
            attrs = node.model_dump(mode="json", by_alias=True, exclude_none=True)["attrs"]
            self.assertIn("is-hover-wash", attrs.get("class", []), f"{node_id} lacks the radial hover wash")

    def test_a_floating_notification_layer_sits_beside_the_header(self) -> None:
        regions.claim(self.app, area="notification", key="note")(_notice)
        layout.CONFIG = layout.LayoutConfig(notification_position="floating")

        header, overlay = layout._header(_Ctx(self.app))
        self.assertNotIn("note", _ids(header))
        self.assertIsNotNone(overlay)
        assert overlay is not None
        self.assertIn("layout-notifications", _ids(overlay))
        self.assertIn("note", _ids(overlay))

    def test_notification_can_live_in_the_header_status_zone(self) -> None:
        regions.claim(self.app, area="notification", key="note")(_notice)
        layout.CONFIG = layout.LayoutConfig(notification_position="header")

        header, overlay = layout._header(_Ctx(self.app))
        self.assertIn("note", _ids(header))
        self.assertIn("layout-status", _ids(header))
        self.assertIsNone(overlay)


class _ShellCtx:
    """The reads `shell()` makes: a slot, an island, and the landing name pass-through."""

    def __init__(self, app: Any, user: str | None = None) -> None:
        self.app = app
        self.user = user
        self.data: dict[str, Any] = {}

    def slot(self, name: str) -> Any:
        return Source(slot=name)

    def island(self, fn: Any, *, key: str | None = None, path: str | None = None) -> Any:
        return h.frame(id=key or getattr(fn, "__name__", "island"))

    def name_landings(self, tree: Any, *, path: str | None = None) -> Any:
        return tree


class TestShell(unittest.TestCase):
    def test_the_shell_mounts_the_login_surface_as_a_modal_layer(self) -> None:
        """reflux draws the login form into slot `auth`, and the placement is a viewport frame.

        A plain row put the form in the grid: opening it pushed the header and body down instead
        of floating over them. The frame's explicit `open` reads reflux's boolean visibility slot
        (`AUTH_OPEN_SLOT`), while its body reads the surface from `auth`; login clears both, so
        the layer and its mask close. The credential marker has its own slot (`TOKEN_SLOT`), read in a
        `display: contents` frame so it is not a grid item.
        """
        app = fresh_app()
        try:
            with mock.patch("reskill.extensions.settings.page.seed", lambda ctx: None):
                tree = asyncio.run(layout.shell(_ShellCtx(app)))
        finally:
            regions.reset(app)
        dumped = tree.model_dump(mode="json", by_alias=True, exclude_none=True)
        shell = _find(dumped, "layout-shell")
        assert shell is not None
        self.assertEqual(shell["attrs"]["grid"]["grid-template-rows"], "auto minmax(0, 1fr)")
        self.assertEqual(
            [child.get("id") for child in shell["children"][:2]],
            ["layout-header", "layout-body"],
            "header and body are the shell's two grid rows; the layer is not one",
        )
        layer = _find(dumped, "layout-auth-layer")
        assert layer is not None, "the shell does not mount the auth layer"
        self.assertEqual(layer["type"], "frame")
        self.assertEqual((layer.get("attrs") or {}).get("place"), "viewport")
        self.assertIs(
            (layer.get("attrs") or {}).get("dismiss"),
            False,
            "the login gate is not dismissible by default",
        )
        self.assertEqual(((layer.get("slot") or {}).get("open") or {}).get("name"), AUTH_OPEN_SLOT)
        self.assertIn(layer, shell["children"], "the layer sits beside the grid, not inside a row")
        inner = _find(layer, "layout-auth")
        assert inner is not None
        self.assertEqual((((inner.get("slot") or {}).get("value") or {}).get("name")), "auth")
        token = _find(dumped, "layout-token")
        assert token is not None
        self.assertEqual((((token.get("slot") or {}).get("value") or {}).get("name")), TOKEN_SLOT)
        self.assertIn("rx-contents", token["attrs"]["class"])

    def test_routes_own_the_height_left_by_the_centre_island(self) -> None:
        """With no centre island, the single auto row would swallow the routes and collapse them to 0."""
        app = fresh_app()
        try:
            with mock.patch("reskill.extensions.settings.page.seed", lambda ctx: None):
                tree = asyncio.run(layout.shell(_ShellCtx(app)))
            dumped = tree.model_dump(mode="json", by_alias=True, exclude_none=True)
            centre = _find(dumped, "layout-center")
            assert centre is not None
            self.assertEqual(centre["attrs"]["grid"]["grid-template-rows"], "minmax(0, 1fr)")

            regions.claim(app, area="center", key="pin")(_notice)
            with mock.patch("reskill.extensions.settings.page.seed", lambda ctx: None):
                tree = asyncio.run(layout.shell(_ShellCtx(app)))
            dumped = tree.model_dump(mode="json", by_alias=True, exclude_none=True)
            centre = _find(dumped, "layout-center")
            assert centre is not None
            self.assertEqual(centre["attrs"]["grid"]["grid-template-rows"], "auto minmax(0, 1fr)")
        finally:
            regions.reset(app)

    def test_login_mask_can_be_allowed_to_dismiss(self) -> None:
        layout.CONFIG = layout.LayoutConfig(login_dismiss=True)
        try:
            app = fresh_app()
            try:
                with mock.patch("reskill.extensions.settings.page.seed", lambda ctx: None):
                    tree = asyncio.run(layout.shell(_ShellCtx(app)))
            finally:
                regions.reset(app)
            dumped = tree.model_dump(mode="json", by_alias=True, exclude_none=True)
            layer = _find(dumped, "layout-auth-layer")
            assert layer is not None
            self.assertIs((layer.get("attrs") or {}).get("dismiss"), True)
        finally:
            layout.CONFIG = layout.LayoutConfig()


if __name__ == "__main__":
    unittest.main()
