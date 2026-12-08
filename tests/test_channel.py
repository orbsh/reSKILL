"""Channel history extension: storage, sidebar, and switching."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from reskill import chat
from reskill.app import build_app
from reskill.extensions.channel import extension as channel
from reskill.extensions.channel.store import SQLiteChannelStore
from tests.fakes import FakeDevice, all_ids, run_sync


class FakeModel:
    name = "fake"

    async def reply(self, context):
        yield "hello"


class TestChannelStore(unittest.TestCase):
    def test_messages_and_titles_are_per_channel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            first = store.ensure("u1")
            store.append(first.id, "u1", "user", "first question")
            store.append(first.id, "u1", "assistant", "first answer")
            second = store.create("u1")
            store.append(second.id, "u1", "user", "second question")

            self.assertEqual([item.title for item in store.list("u1")], ["second question", "first question"])
            self.assertEqual(
                [(item.role, item.content) for item in store.messages(first.id, "u1", 10)],
                [("user", "first question"), ("assistant", "first answer")],
            )
            self.assertEqual(store.ensure("u1").id, second.id)


class TestChannelPage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteChannelStore(Path(self.tmp.name) / "channels.sqlite3")
        self.old_factory = chat.settings.model_factory
        chat.settings.model_factory = lambda ctx: FakeModel()
        self.app = build_app(auth=False)
        self.ext = sys.modules["reskill_ext_channel"]
        setattr(self.ext, "store", self.store)
        channel.store = self.store
        chat.settings.channel_store = self.store
        chat.settings.channel_view = None

    def tearDown(self) -> None:
        chat.settings.model_factory = self.old_factory
        chat.settings.channel_store = None
        chat.settings.channel_view = None
        chat.settings.channel_refresh = None
        setattr(self.ext, "store", None)
        channel.store = None
        self.tmp.cleanup()

    def _draw(self, user: str = "u1") -> FakeDevice:
        device = FakeDevice(path="/chat", app=self.app)
        device.data["user"] = user
        run_sync(self.app._draw(device))
        return device

    def test_the_sidebar_lists_channels_and_switches(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)
        old_id = first.session_id

        ids = [
            node_id
            for frame in device.frames
            for op in frame
            for node_id in all_ids(op.get("data"))
        ]
        self.assertIn("layout-shell", ids)
        self.assertIn("channel-sidebar", ids)
        self.assertIn("channel-new", ids)

        signal = device.data["channel_list_signal"]
        self.assertEqual([item[1][1] for item in signal.value], ["新对话"])

        async def scenario() -> None:
            await chat.send(ctx, first, "hello")

        run_sync(scenario())
        self.assertEqual(self.store.messages(old_id, "u1", 10)[0].content, "hello")
        self.assertEqual(self.store.list("u1")[0].title, "hello")
        self.assertEqual([item[1][1] for item in signal.value], ["hello"])
        self.assertEqual(first.messages.shown, ("message-1", "message-2"))
        ids = [
            node_id
            for frame in device.frames
            for op in frame
            if isinstance(op, dict)
            for node_id in all_ids(op.get("data"))
        ]
        self.assertIn("message-1", ids)
        self.assertIn("message-2", ids)

        second = self.store.create("u1")
        channel._refresh(ctx)
        self.assertEqual(len(signal.value), 2)
        actions = [
            op.get("action")
            for frame in device.frames
            for op in frame
            if isinstance(op, dict)
        ]
        self.assertIn("append", actions)

        ctx.data["channel_id"] = second.id
        ctx.data.pop("chat", None)
        switched = chat.state(ctx)
        self.assertEqual(switched.session_id, second.id)
        self.assertEqual(switched.turns, [])
        self.assertNotEqual(switched.session_id, old_id)
        run_sync(self.app._draw(device))
        self.assertEqual(switched.messages.shown, ())


if __name__ == "__main__":
    unittest.main()
