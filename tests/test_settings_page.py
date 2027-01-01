"""The settings page builds each token kind with a builder that exists.

Regression: the colour branch called `h.color`, a builder reflux dropped when a colour became a
`picker` kind (fluxen ADR 0052). Nothing imported the page in a test, so the breakage only showed
up when a browser drew it.
"""

from __future__ import annotations

import unittest
from typing import Any, cast

from reflux.sdk.types import InputKind

from reskill.extensions.settings.page import field, page


class TheFieldKinds(unittest.TestCase):
    def control(self, name: str, kind: str, value: str) -> dict[str, Any]:
        """A field is a row: label, control, preview. The control is the second child."""
        row = field(name, kind, value).model_dump(exclude_none=True)
        self.assertEqual(row["type"], "frame")
        return row["children"][1]

    def test_a_colour_is_a_stated_picker(self):
        node = self.control("accent", "color", "0.7 0.12 200")
        self.assertEqual(node["type"], "picker")
        self.assertEqual(node["attrs"]["kind"], {"type": "color"})
        self.assertEqual(node["slot"]["value"]["default"], "0.7 0.12 200")
        self.assertEqual(node["slot"]["placeholder"]["default"], "0.98 0.06 107.14")
        self.assertEqual(node["tag"], "accent")

    def test_a_keyword_is_a_folded_picker(self):
        node = self.control("border-style", "keyword", "")
        self.assertEqual(node["type"], "picker")
        self.assertTrue(node["attrs"]["expand"])
        self.assertEqual(node["slot"]["value"]["default"], "")
        self.assertEqual(node["slot"]["placeholder"]["default"], "solid")

    def test_a_font_is_a_text_field(self):
        node = self.control("font-family", "font", "system-ui")
        self.assertEqual(node["type"], "input")
        self.assertEqual(node["attrs"]["kind"], InputKind.text)

    def test_an_easing_is_a_text_field(self):
        node = self.control("motion-easing", "easing", "ease")
        self.assertEqual(node["type"], "input")
        self.assertEqual(node["attrs"]["kind"], InputKind.text)

    def test_a_duration_is_a_number_field(self):
        node = self.control("motion-duration", "duration", "180")
        self.assertEqual(node["type"], "input")
        self.assertEqual(node["attrs"]["kind"], InputKind.number)

    def test_a_frame_fade_duration_is_a_number_field(self):
        node = self.control("frame-fade-duration", "duration", "600")
        self.assertEqual(node["type"], "input")
        self.assertEqual(node["attrs"]["kind"], InputKind.number)

    def test_a_frame_fade_easing_is_a_text_field(self):
        node = self.control("frame-fade-easing", "easing", "ease")
        self.assertEqual(node["type"], "input")
        self.assertEqual(node["attrs"]["kind"], InputKind.text)

    def test_a_length_is_a_number_field(self):
        node = self.control("round", "length", "6px")
        self.assertEqual(node["type"], "input")
        self.assertEqual(node["attrs"]["kind"], InputKind.number)

    def test_a_colour_preview_uses_classes_not_inline_style(self):
        row = field("accent", "color", "0.7 0.12 200").model_dump(exclude_none=True, by_alias=True)
        preview = row["children"][2]
        self.assertEqual(preview["type"], "frame")
        self.assertEqual(preview["attrs"]["class"], ["rx-swatch", "rx-swatch-accent"])
        self.assertNotIn("style", preview["attrs"])


class TheWholePage(unittest.TestCase):
    """The page draws with fake slots — the regression was in the builder call, one level down."""

    class Slot:
        def __init__(self):
            self.items: list[Any] = []
            self.value: Any = None

        def append(self, node):
            self.items.append(node)

        def set(self, node):
            self.value = node

    class Ctx:
        def __init__(self):
            self.data: dict[str, Any] = {}
            self.slots: dict[str, Any] = {}

        def slot(self, name: str):
            return self.slots.setdefault(name, TheWholePage.Slot())

    def test_it_draws(self):
        ctx = self.Ctx()
        tree = page(cast(Any, ctx), None).model_dump(exclude_none=True)
        self.assertEqual(tree["type"], "frame")
        self.assertIn("loom", {child["type"] for child in tree["children"]})
        self.assertIn("__CONFIG__", ctx.slots)
        attrs = tree.get("attrs") or {}
        self.assertIn("scrolly", attrs.get("class_") or attrs.get("class") or [], "the settings page is its own scroll container")
        self.assertEqual(attrs.get("grid", {}).get("height"), "100%")
        self.assertEqual(attrs.get("grid", {}).get("min-height"), "0")


if __name__ == "__main__":
    unittest.main()
