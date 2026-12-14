"""The layout's header is one row with three zones, and its notification layer has one home.

Regions are the layout's own registry (ADR 0008 §3: they are not a reflux concept), keyed by app — so
a test claims them on a fresh app and nothing leaks into the next case.
"""

from __future__ import annotations

import unittest
from typing import Any

from reflux.sdk import h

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


if __name__ == "__main__":
    unittest.main()
