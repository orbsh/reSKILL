"""The layout's header is one row with three zones, and its notification layer has one home."""

from __future__ import annotations

import unittest
from typing import Any

from reflux.sdk import h

from reskill.ext.contributions import HOST, Region
from reskill.extensions.layout import extension as layout
from tests.fakes import all_ids


class _Ctx:
    """Only the one context method `_header` consumes."""

    def island(self, fn: Any, *, key: str | None = None, path: str | None = None) -> Any:
        return h.frame(id=key or getattr(fn, "__name__", "island"))


def _notice(scope: Any, props: dict[str, Any]) -> Any:
    return h.text("notice")


def _ids(node: Any) -> list[str]:
    return all_ids(node.model_dump(mode="json", by_alias=True, exclude_none=True))


class TestHeader(unittest.TestCase):
    def setUp(self) -> None:
        self.regions = list(HOST.regions)
        self.config = layout.CONFIG
        HOST.regions.clear()
        HOST.regions.extend(
            [
                Region(area="nav", key="nav", fn=_notice),
                Region(area="status", key="status", fn=_notice),
                Region(area="profile", key="profile", fn=_notice),
            ]
        )

    def tearDown(self) -> None:
        HOST.regions.clear()
        HOST.regions.extend(self.regions)
        layout.CONFIG = self.config

    def test_the_header_has_left_center_and_right_zones(self) -> None:
        header, overlay = layout._header(_Ctx())
        ids = _ids(header)
        self.assertIn("layout-header", ids)
        self.assertIn("layout-nav", ids)
        self.assertIn("layout-status", ids)
        self.assertIn("layout-profile", ids)
        self.assertIsNone(overlay)

    def test_a_floating_notification_layer_sits_beside_the_header(self) -> None:
        HOST.regions.append(Region(area="notification", key="note", fn=_notice))
        layout.CONFIG = layout.LayoutConfig(notification_position="floating")

        header, overlay = layout._header(_Ctx())
        self.assertNotIn("note", _ids(header))
        self.assertIsNotNone(overlay)
        assert overlay is not None
        self.assertIn("layout-notifications", _ids(overlay))
        self.assertIn("note", _ids(overlay))

    def test_notification_can_live_in_the_header_status_zone(self) -> None:
        HOST.regions.append(Region(area="notification", key="note", fn=_notice))
        layout.CONFIG = layout.LayoutConfig(notification_position="header")

        header, overlay = layout._header(_Ctx())
        self.assertIn("note", _ids(header))
        self.assertIn("layout-status", _ids(header))
        self.assertIsNone(overlay)


if __name__ == "__main__":
    unittest.main()
