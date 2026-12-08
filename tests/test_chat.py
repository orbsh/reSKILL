"""The chat page and its islands."""

from __future__ import annotations

import unittest

from reflux.sdk import h

from reskill import chat
from reskill.app import build_app
from reskill.model import SkillViewsEvent
from tests.fakes import FakeDevice, all_ids, all_texts, run_sync


class FakeModel:
    name = "fake"

    def __init__(self, items: list | None = None) -> None:
        self.contexts: list[list] = []
        self.items = items

    async def reply(self, context):
        self.contexts.append(list(context))
        if self.items is not None:
            for item in self.items:
                yield item
            return
        for piece in ("hel", "lo"):
            yield piece


def _page(app, path="/chat"):
    device = FakeDevice(path=path, app=app)
    run_sync(app._draw(device))
    for frame in device.frames:
        for op in frame:
            if op.get("action") == "set" and op.get("slot") == "routes":
                return op["data"]
    raise AssertionError("no page drawn")


class TestChatPage(unittest.TestCase):
    def setUp(self) -> None:
        self._old_factory = chat.settings.model_factory

    def tearDown(self) -> None:
        chat.settings.model_factory = self._old_factory

    def test_the_composer_is_an_island(self) -> None:
        app = build_app(auth=False)
        self.assertIn("composer", app.islands)
        node = _page(app)
        self.assertIn("composer-row", all_ids(node))
        self.assertIn("messages", all_ids(node))

    def test_send_streams_into_the_reply_slot(self) -> None:
        model = FakeModel()
        chat.settings.model_factory = lambda ctx: model
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "hi")
            await state.task

        run_sync(scenario())
        self.assertEqual([turn.text for turn in state.turns], ["hi", "hello"])
        self.assertFalse(state.busy)
        self.assertEqual(model.contexts[0][-1].text, "hi")
        self.assertIn("2 轮", state.status())

    def test_skill_views_are_placed_in_the_assistant_row(self) -> None:
        model = FakeModel(
            [
                SkillViewsEvent(
                    [{"type": "text", "source": {"default": "找到 2 个商品"}}]
                )
            ]
        )
        chat.settings.model_factory = lambda ctx: model
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "hi")
            await state.task

        run_sync(scenario())
        appended = [
            op
            for frame in device.frames
            for op in frame
            if op.get("action") == "append" and op.get("slot") == "reply.1.views"
        ]
        self.assertEqual(len(appended), 1)
        self.assertEqual(appended[0]["data"]["type"], "text")

    def test_skill_views_can_reference_a_registered_island(self) -> None:
        model = FakeModel(
            [
                SkillViewsEvent(
                    [{"island": "product_card", "key": "product:1", "props": {"label": "杯"}}]
                )
            ]
        )
        chat.settings.model_factory = lambda ctx: model
        app = build_app(auth=False)

        def product_card(ctx, scope, props):
            return h.text(props["label"], id="product-card")

        app.island("product_card")(product_card)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "hi")
            await state.task

        run_sync(scenario())
        appended = [
            op
            for frame in device.frames
            for op in frame
            if op.get("action") == "append" and op.get("slot") == "reply.1.views"
        ]
        self.assertEqual(appended[0]["data"]["id"], "product-card")

    def test_an_empty_message_is_refused(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "   ")

        run_sync(scenario())
        self.assertEqual(state.total, 0)
        self.assertIsNone(state.task)
        status = next(op for op in device.frames[-1] if op.get("slot") == "status")
        self.assertTrue(any("空消息" in text for text in all_texts(status["data"])))


if __name__ == "__main__":
    unittest.main()
