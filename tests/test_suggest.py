"""The suggest extension: generation, storage, inline candidates and the composer picker."""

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
from reskill.extensions.suggest.store import SuggestStore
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


class SuggestStoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.store = SuggestStore(str(Path(self._dir.name) / "suggest.sqlite3"))

    def tearDown(self) -> None:
        self.store.close()
        os.chdir(self._old)
        self._dir.cleanup()

    def test_save_get_and_latest_for_session(self) -> None:
        self.assertIsNone(self.store.get("c:1"))
        self.store.save("c:1", "c", "1", ["a", "b"])
        self.assertEqual(self.store.get("c:1"), ["a", "b"])
        self.assertEqual(self.store.latest_for_session("c"), ["a", "b"])
        self.store.save("c:2", "c", "2", [])
        self.assertEqual(self.store.latest_for_session("c"), [])
        self.assertEqual(self.store.get("c:1"), ["a", "b"])


class SuggestContributionCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.path = str(Path(self._dir.name) / "suggest.sqlite3")
        self.app = fresh_app()
        register(self.app, "chat", auth=False)
        register(self.app, "suggest", config={"path": self.path}, auth=False)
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

    def test_tail_before_generation_is_an_empty_slot_placeholder(self) -> None:
        nodes = self._fn("message_tail")(self.ctx, self.ref)
        self.assertEqual(len(nodes), 1)
        dumped = _dump(nodes)
        self.assertIn("rx-suggestions-slot", dumped)
        self.assertIn("suggest.inline.", dumped)

    def test_turn_done_stores_texts_and_writes_the_inline_slot(self) -> None:
        before = len(self.device.frames)
        result = self._fn("turn_done")(self.ctx, self.chat, self.ref)
        self.assertTrue(asyncio.iscoroutine(result))
        asyncio.run(result)
        store = SuggestStore(self.path)
        try:
            self.assertEqual(store.get("chan-1:9"), ["好的", "再说说"])
        finally:
            store.close()
        frames = _dump(self.device.frames[before:])
        self.assertIn("rx-suggestions", frames)
        self.assertIn("好的", frames)
        self.assertIn("再说说", frames)

    def test_tail_after_generation_returns_static_candidates(self) -> None:
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        nodes = self._fn("message_tail")(self.ctx, self.ref)
        dumped = _dump(nodes)
        self.assertIn("rx-suggestions", dumped)
        self.assertIn("好的", dumped)
        picks = [entry for entry in self.device.landings.values() if entry[0].__name__ == "on_pick"]
        self.assertGreaterEqual(len(picks), 2)

    def test_clicking_a_candidate_sends_it_as_the_user_reply(self) -> None:
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        self._fn("message_tail")(self.ctx, self.ref)
        picks = [entry for entry in self.device.landings.values() if entry[0].__name__ == "on_pick"]
        self.assertTrue(picks)
        sent: list[str] = []
        old_send = chat.send

        async def fake_send(ctx, current, text):
            sent.append(text)

        chat.send = fake_send
        try:
            async def click():
                await picks[0][0](None)
                await asyncio.sleep(0)
                await asyncio.sleep(0)

            asyncio.run(click())
        finally:
            chat.send = old_send
        self.assertEqual(sent, ["好的"])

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

    def test_no_candidates_stores_empty_and_tail_contributes_nothing(self) -> None:
        self.module.propose = lambda transcript: []
        asyncio.run(self._fn("turn_done")(self.ctx, self.chat, self.ref))
        store = SuggestStore(self.path)
        try:
            self.assertEqual(store.get("chan-1:9"), [])
        finally:
            store.close()
        self.assertEqual(self._fn("message_tail")(self.ctx, self.ref), [])


if __name__ == "__main__":
    unittest.main()
