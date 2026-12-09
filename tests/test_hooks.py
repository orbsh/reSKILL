"""Exclusive hooks are declared at registration, not by a hard-coded name list."""

from __future__ import annotations

import unittest

from reskill.core.ext.hooks import (
    register_hook,
    registered_hooks,
    reset_hooks,
)


class TestExclusiveHooks(unittest.TestCase):
    def setUp(self) -> None:
        reset_hooks()

    def tearDown(self) -> None:
        reset_hooks()

    def test_ordinary_hooks_accept_many_handlers(self) -> None:
        async def first(_event):
            return "first"

        async def second(_event):
            return "second"

        register_hook("skill.visible", first, ext="permissions")
        register_hook("skill.visible", second, ext="tenant")

        self.assertEqual(registered_hooks()["skill.visible"], ["permissions", "tenant"])

    def test_an_exclusive_hook_rejects_a_second_handler(self) -> None:
        async def first(_event):
            return "first"

        async def second(_event):
            return "second"

        register_hook("skill.catalog", first, ext="skills", exclusive=True)
        with self.assertRaises(RuntimeError):
            register_hook("skill.catalog", second, ext="other")

        self.assertEqual(registered_hooks()["skill.catalog"], ["skills"])

    def test_an_exclusive_hook_rejects_a_later_exclusive_handler(self) -> None:
        async def first(_event):
            return "first"

        async def second(_event):
            return "second"

        register_hook("custom.provider", first, ext="first")
        with self.assertRaises(RuntimeError):
            register_hook("custom.provider", second, ext="second", exclusive=True)

        self.assertEqual(registered_hooks()["custom.provider"], ["first"])

    def test_exclusivity_is_not_tied_to_a_hook_name(self) -> None:
        async def first(_event):
            return "first"

        async def second(_event):
            return "second"

        register_hook("completely.new.point", first, ext="first", exclusive=True)
        with self.assertRaises(RuntimeError):
            register_hook("completely.new.point", second, ext="second")

        self.assertEqual(registered_hooks()["completely.new.point"], ["first"])


if __name__ == "__main__":
    unittest.main()
