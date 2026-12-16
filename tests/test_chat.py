"""The chat page and its islands."""

from __future__ import annotations

import unittest

from reskill import chat
from reskill.app import build_app
from reskill.model import ReskillModel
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

    def test_the_message_list_carries_the_chat_layout_and_both_row_shells(self) -> None:
        """Container shape is the layout's: one chat stream, and one shell per sender."""
        app = build_app(auth=False)
        node = _page(app)

        def find(item, wanted):
            if isinstance(item, dict):
                if item.get("id") == wanted:
                    return item
                for value in item.values():
                    found = find(value, wanted)
                    if found is not None:
                        return found
            elif isinstance(item, list):
                for value in item:
                    found = find(value, wanted)
                    if found is not None:
                        return found
            return None

        tiles = find(node, "messages")
        assert tiles is not None
        self.assertEqual(tiles["attrs"]["class"], ["box", "ac-stretch", "gap", "scrolly"])
        self.assertEqual(tiles["attrs"].get("wrap"), "nowrap", "a vertical chat stream must not wrap into horizontal columns")
        shells = {item["attrs"]["selector"]: item["attrs"]["class"] for item in tiles.get("items") or []}
        self.assertEqual(set(shells), {"user", "assistant"})
        self.assertIn("as-end", shells["user"])
        self.assertIn("primary", shells["user"])
        self.assertIn("as-start", shells["assistant"])
        self.assertNotIn("primary", shells["assistant"])

    def test_each_message_row_names_its_sender(self) -> None:
        from reflux.sdk import dump  # noqa: PLC0415

        class Message:
            def __init__(self, role: str, text: str) -> None:
                self.role, self.text, self.views = role, text, ""

        user = dump(chat._message_node(Message("user", "hi"), "u-1"))
        assistant = dump(chat._message_node(Message("assistant", "yo"), "a-1"))
        self.assertEqual(user["attrs"]["selector"], "user")
        self.assertEqual(assistant["attrs"]["selector"], "assistant")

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


class TestTurnMetadata(unittest.TestCase):
    """A credential the login hands over rides the real model into the turn."""

    def setUp(self) -> None:
        self._old_factory = chat.settings.model_factory

    def tearDown(self) -> None:
        chat.settings.model_factory = self._old_factory

    def test_the_turn_carries_what_the_login_handed_over(self) -> None:
        app = build_app(auth=False)

        @app.hooks.context.metadata
        async def hand_over(ctx, metadata) -> None:
            metadata["access_token"] = "***"

        seen: dict = {}

        class Agent:
            async def arun(self, prompt, **kwargs):
                if False:  # an async generator that answers nothing
                    yield ""

        def factory(**kwargs):
            seen["context"] = kwargs["context"]
            seen["runtime"] = kwargs["context"].metadata.get("skill_runtime")
            return Agent()

        chat.settings.model_factory = lambda ctx: ReskillModel(
            user_id=ctx.user,
            session_id=chat.session_id_for(ctx),
            factory=factory,
            include_history=False,
            hooks=ctx.app.hooks,
            ctx=ctx,
        )
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "hi")
            await state.task

        run_sync(scenario())
        self.assertEqual(seen["context"].metadata["access_token"], "***")
        self.assertEqual(seen["runtime"].metadata["access_token"], "***")


if __name__ == "__main__":
    unittest.main()
