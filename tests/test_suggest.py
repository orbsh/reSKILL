"""The suggest extension: generation, ephemeral memory and the composer above-input picker."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from reskill import chat
from reskill.ext import chat_ui
from reskill.model import Turn
from tests.fakes import FakeDevice

from tests.harness import fresh_app, register


def _dump(node) -> str:
    from reflux.sdk import dump

    def wire(item):
        if hasattr(item, "model_dump"):
            return dump(item)
        if isinstance(item, dict):
            return {key: wire(value) for key, value in item.items()}
        if isinstance(item, (list, tuple)):
            return [wire(value) for value in item]
        return item

    return json.dumps(wire(node), ensure_ascii=False)


class SuggestContributionCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.app = fresh_app()
        register(self.app, "chat", auth=False)
        register(self.app, "suggest", auth=False)
        self.module = sys.modules["reskill.extensions.suggest.extension"]
        self._old_propose = self.module.propose
        self.module.propose = lambda transcript: ["好的", "再说说"]
        self.device = FakeDevice(path="/chat", app=self.app)
        self.device.data["user"] = "alice"
        self.device.data["channel_id"] = "chan-1"
        self.ctx = self.app.context(self.device)
        self.chat = SimpleNamespace(
            session_id="chan-1",
            turns=[Turn("user", "你好"), Turn("assistant", "我是助手")],
        )
        self.ref = chat.MessageRef(
            row_id="message-9",
            message_id="9",
            session_id="chan-1",
            role="assistant",
            text="我是助手",
        )

    def tearDown(self) -> None:
        self.module.propose = self._old_propose
        os.chdir(self._old)
        self._dir.cleanup()

    def _fn(self, area: str):
        [fn] = chat_ui.contributions(self.app, area)
        return fn

    def test_suggest_registers_no_message_tail_contribution(self) -> None:
        self.assertFalse(chat_ui.contributions(self.app, "message_tail"))
        self.assertFalse(chat_ui.contributions(self.app, "message_footer"))

    def test_turn_done_keeps_texts_in_memory_and_syncs_composer_rows(self) -> None:
        before = len(self.device.frames)
        result = self._fn("turn_done")(self.ctx, self.chat, self.ref)
        self.assertTrue(asyncio.iscoroutine(result))
        asyncio.run(result)
        self.assertEqual(self.ctx.data["suggest_texts"]["chan-1"], ["好的", "再说说"])
        self.assertFalse((Path(self._dir.name) / ".reskill").exists())
        frames = _dump(self.device.frames[before:])
        self.assertIn("suggest.picker", frames)
        self.assertIn("好的", frames)
        self.assertIn("再说说", frames)

    def test_a_new_connection_does_not_restore_old_candidates(self) -> None:
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        fresh = FakeDevice(path="/chat", app=self.app)
        fresh.data["user"] = "alice"
        fresh.data["channel_id"] = "chan-1"
        fresh_ctx = self.app.context(fresh)
        self._fn("composer")(fresh_ctx, self.chat)
        self.assertNotIn("suggest_picker", fresh_ctx.data)
        self.assertNotIn("好的", _dump(fresh.frames))

    def test_composer_contribution_is_a_picker_with_rows_synced(self) -> None:
        before = len(self.device.frames)
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        nodes = self._fn("composer")(self.ctx, self.chat)
        self.assertEqual(len(nodes), 1)
        dumped = _dump(nodes)
        self.assertIn('"type": "picker"', dumped)
        self.assertIn("rx-suggest-picker", dumped)
        self.assertIn("suggest.picker", dumped)
        appended = _dump(self.device.frames[before:])
        self.assertIn("好的", appended)
        self.assertIn("再说说", appended)
        ids = self.ctx.data["suggest_picker"]["ids"]
        self.assertEqual(len(ids), 2)
        # calling again with the same latest suggestions does not churn the slot
        before = len(self.device.frames)
        self._fn("composer")(self.ctx, self.chat)
        self.assertEqual(len(self.device.frames), before)

    def test_no_candidates_stores_empty_and_clears_picker_rows(self) -> None:
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        self.assertEqual(len(self.ctx.data["suggest_picker"]["ids"]), 2)
        self.module.propose = lambda transcript: []
        before = len(self.device.frames)
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        self.assertEqual(self.ctx.data["suggest_texts"]["chan-1"], [])
        self._fn("composer")(self.ctx, self.chat)
        self.assertEqual(self.ctx.data["suggest_picker"]["ids"], [])
        frames = _dump(self.device.frames[before:])
        self.assertIn('"action": "remove"', frames)

    def test_switching_sessions_drops_old_candidates(self) -> None:
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        self.assertIn("chan-1", self.ctx.data["suggest_texts"])
        other = SimpleNamespace(session_id="chan-2", turns=[])
        before = len(self.device.frames)
        self._fn("composer")(self.ctx, other)
        self.assertNotIn("chan-1", self.ctx.data["suggest_texts"])
        self.assertEqual(self.ctx.data.get("suggest_picker", {}).get("ids"), [])
        self.assertIn('"action": "remove"', _dump(self.device.frames[before:]))
        self._fn("composer")(self.ctx, self.chat)
        self.assertEqual(self.ctx.data.get("suggest_picker", {}).get("ids"), [])


if __name__ == "__main__":
    unittest.main()
