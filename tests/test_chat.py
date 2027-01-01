"""The chat page and its islands."""

from __future__ import annotations

import asyncio
import json
import unittest

from reflux.sdk import dump

from reskill import chat
from reskill.app import build_app
from reskill.core.events import ReasoningContentDeltaEvent
from reskill.model import ReskillModel, Turn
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


def _find(item, predicate):
    if isinstance(item, dict):
        if predicate(item):
            return item
        for value in item.values():
            found = _find(value, predicate)
            if found is not None:
                return found
    elif isinstance(item, list):
        for value in item:
            found = _find(value, predicate)
            if found is not None:
                return found
    return None


class TestChatPage(unittest.TestCase):
    def setUp(self) -> None:
        self._old_factory = chat.settings.model_factory

    def tearDown(self) -> None:
        chat.settings.model_factory = self._old_factory

    def test_the_chat_page_has_no_title_or_status_row(self) -> None:
        node = _page(build_app(auth=False))
        self.assertNotIn("status", all_ids(node))
        self.assertNotIn("就绪", all_texts(node))

    def test_the_composer_is_an_island(self) -> None:
        app = build_app(auth=False)
        self.assertIn("composer", app.islands)
        node = _page(app)
        self.assertIn("composer-row", all_ids(node))
        self.assertIn("messages", all_ids(node))
        composer = _find(node, lambda item: item.get("id") == "composer")
        assert composer is not None
        classes = composer.get("attrs", {}).get("class", [])
        self.assertNotIn("pad-x-lg", classes)
        self.assertNotIn("pad-y-lg", classes)

    def test_the_composer_status_is_attached_with_head_pos(self) -> None:
        node = _page(build_app(auth=False))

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

        def find_class(item, wanted):
            if isinstance(item, dict):
                if wanted in item.get("attrs", {}).get("class", []):
                    return item
                for value in item.values():
                    found = find_class(value, wanted)
                    if found is not None:
                        return found
            elif isinstance(item, list):
                for value in item:
                    found = find_class(value, wanted)
                    if found is not None:
                        return found
            return None

        shell = find_class(node, "rx-composer-shell")
        assert shell is not None
        self.assertEqual(shell["attrs"]["head_pos"], {"h": "left", "v": "top"})
        self.assertEqual(shell.get("head", {}).get("id"), "composer-status")
        self.assertNotIn("rx-corner-tl", shell.get("head", {}).get("attrs", {}).get("class", []))
        field = find_class(node, "rx-composer-field")
        assert field is not None
        self.assertEqual(field["type"], "loom")
        self.assertTrue(field["attrs"]["box"])
        layout = find_class(node, "rx-composer-layout")
        assert layout is not None
        self.assertEqual(layout["type"], "frame")
        self.assertIn("stack", layout["attrs"]["class"])
        self.assertIn("stack-actions", json.dumps(layout, ensure_ascii=False))

    def test_the_composer_hint_is_the_placeholder_not_a_line_below(self) -> None:
        hint = "回答逐块流出，可停止；模型失败显示为一条消息。"
        node = _page(build_app(auth=False))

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

        composer = find(node, "composer")
        assert composer is not None
        self.assertEqual(composer["slot"]["placeholder"]["default"], hint)
        self.assertNotIn(hint, all_texts(node), "the hint must be the input's placeholder, not a line below it")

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
        self.assertEqual(tiles["type"], "tiles")
        self.assertEqual(tiles["attrs"]["class"], ["box", "ac-stretch", "gap"])
        self.assertEqual(tiles["attrs"].get("overflow"), "grow", "a vertical chat stream must not wrap into horizontal columns")
        self.assertNotIn("wrap", tiles["attrs"])
        self.assertNotIn("items", tiles, "speaker styling is keyed by row role, not template shells")

    def test_each_message_row_names_its_sender(self) -> None:
        from reflux.sdk import dump  # noqa: PLC0415

        class Message:
            def __init__(self, role: str, text: str) -> None:
                self.role, self.text, self.views = role, text, ""

        user = dump(chat._message_node(Message("user", "hi"), "u-1"))
        assistant = dump(chat._message_node(Message("assistant", "yo"), "a-1"))
        self.assertEqual(user["attrs"]["role"], "user")
        self.assertEqual(assistant["attrs"]["role"], "assistant")
        self.assertIn("rx-message-assistant", assistant["children"][0]["attrs"]["class"])

    def test_the_views_draw_above_the_answer_text(self) -> None:
        """Process rows and skill views precede the answer, live and from history."""
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        reply = ctx.slot("reply.order.1")
        views = ctx.slot("reply.order.1.views")

        live = dump(chat._message_node(chat.Live(reply, views), "live-1"))
        self.assertIn("rx-message-live", live["attrs"]["class"])
        bubble, footer = live["children"]
        self.assertEqual(len(bubble["children"]), 2)
        self.assertEqual(bubble["children"][0]["slot"]["value"]["name"], views.name)
        self.assertEqual(bubble["children"][1]["slot"]["value"]["name"], reply.name)
        self.assertIn("本内容由AI生成", json.dumps(footer, ensure_ascii=False))
        self.assertIn("rx-stop-icon", json.dumps(footer, ensure_ascii=False))
        self.assertIn("reflux-copy", json.dumps(footer, ensure_ascii=False))
        actions = footer["children"][0]
        self.assertIn("rx-message-actions", actions["attrs"]["class"])
        self.assertIn("nogrow", actions["attrs"]["class"])
        self.assertEqual(len(actions["children"]), 2)
        self.assertNotIn("nogrow", json.dumps(actions["children"][0], ensure_ascii=False))
        self.assertIn("reflux-copy", json.dumps(actions["children"][0], ensure_ascii=False))
        self.assertNotIn("nogrow", json.dumps(actions["children"][1], ensure_ascii=False))
        self.assertIn("rx-stop-icon", json.dumps(actions["children"][1], ensure_ascii=False))
        note = footer["children"][1]
        self.assertIn("rx-message-note", note["attrs"]["class"])
        self.assertIn("本内容由AI生成", json.dumps(note, ensure_ascii=False))
        self.assertIn("reflux-copy-text", json.dumps(bubble, ensure_ascii=False))
        self.assertIn("reflux-copy-scope", live["attrs"]["class"])

        rows = json.dumps([{"kind": "thinking", "text": "先想一下"}])
        history = dump(chat._message_node(Turn("assistant", "答完了", rows), "m-1"))
        self.assertNotIn("rx-message-live", history["attrs"]["class"])
        self.assertIn("reflux-copy-scope", history["attrs"]["class"])
        bubble, footer = history["children"]
        first, second = bubble["children"]
        self.assertIn("先想一下", json.dumps(first, ensure_ascii=False))
        self.assertNotIn("答完了", json.dumps(first, ensure_ascii=False))
        self.assertIn("答完了", json.dumps(second, ensure_ascii=False))
        self.assertIn("reflux-copy-text", json.dumps(second, ensure_ascii=False))
        self.assertIn("本内容由AI生成", json.dumps(footer, ensure_ascii=False))

    def test_the_ai_note_lives_outside_the_bubble_and_the_composer_has_no_stop(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        page = _page(app)
        self.assertIsNone(_find(page, lambda item: item.get("id") == "stop"))
        self.assertNotIn("rx-icon-stop", json.dumps(page, ensure_ascii=False))

        ctx = app.context(device)
        reply = ctx.slot("reply.order.1")
        views = ctx.slot("reply.order.1.views")
        live = dump(chat._message_node(chat.Live(reply, views), "live-1", ctx=ctx))
        bubble, footer = live["children"]
        self.assertIn("rx-message-assistant", bubble["attrs"]["class"])
        self.assertIn("rx-message-footer", footer["attrs"]["class"])
        note = _find(footer, lambda item: (((item.get("slot") or {}).get("value") or {}).get("default")) == "本内容由AI生成")
        self.assertIsNotNone(note)
        self.assertIn("rx-muted", note["attrs"]["class"])
        self.assertIn("text-sm", note["attrs"]["class"])
        stop = _find(footer, lambda item: item.get("id") == "live-1-stop")
        self.assertIsNotNone(stop)
        button = _find(
            stop,
            lambda item: "rx-icon-stop" in item.get("attrs", {}).get("class", []),
        )
        self.assertIsNotNone(button)
        self.assertIn("rx-stop-icon", json.dumps(stop, ensure_ascii=False))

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

    def test_the_thinking_part_is_small_muted_text_and_not_answer_text(self) -> None:
        """The model's thinking rides the views envelope as `kind: thinking`, styled small + muted."""
        model = FakeModel([ReasoningContentDeltaEvent("先想"), ReasoningContentDeltaEvent("一下"), "hel", "lo"])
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
        self.assertEqual(state.turns[-1].text, "hello")
        rows = json.loads(state.turns[-1].views)
        self.assertEqual(rows[0], {"kind": "thinking", "text": "先想一下"})

        ops = [op for frame in device.frames for op in frame]
        reply = f"reply.{state.slot_key}.1"
        node = next(
            op["data"]
            for op in ops
            if op.get("action") == "append"
            and op.get("slot") == f"{reply}.views"
            and isinstance(op.get("data"), dict)
            and op["data"].get("id") == "thinking-1"
        )
        self.assertEqual(node["attrs"]["class"], ["rx-thinking", "is-card"])
        self.assertEqual(node["attrs"]["open"], {"toggle": False})
        body = node["children"][0]
        head_row = node["head"]
        icon, head = head_row["children"]
        self.assertEqual(icon["type"], "glyph")
        self.assertEqual(icon["attrs"]["preset"], "thinking")
        self.assertIn("rx-thinking-icon", icon["attrs"]["class"])
        self.assertIn("rx-muted", head["attrs"]["class"])
        self.assertIn("text-sm", head["attrs"]["class"])
        self.assertTrue(head["attrs"]["live"])
        self.assertEqual(head["slot"]["value"]["name"], f"{reply}.thinking-preview")
        self.assertEqual(body["slot"]["value"]["name"], f"{reply}.thinking")
        self.assertIn("rx-muted", body["attrs"]["class"])
        self.assertIn("text-sm", body["attrs"]["class"])
        self.assertIn("rx-thinking-head", head["attrs"]["class"])
        self.assertIn("rx-thinking-body", body["attrs"]["class"])
        chunks = [
            op["value"]
            for op in ops
            if op.get("action") == "patch" and op.get("slot") == f"{reply}.thinking"
        ]
        self.assertEqual("".join(chunks), "先想一下")

        # History rebuilds the same one-line disclosure from the stored row, with both the head
        # and the body reading the stored string (one source, no second copy).
        stored = chat._message_node(Turn("assistant", "hello", state.turns[-1].views), "a-1")
        frame = _find(dump(stored), lambda item: "rx-thinking" in item.get("attrs", {}).get("class", []))
        assert frame is not None
        self.assertEqual(frame["attrs"]["open"], {"toggle": False})
        icon, head = frame["head"]["children"]
        self.assertEqual(icon["attrs"]["preset"], "thinking")
        self.assertEqual(head["slot"]["value"]["default"], "先想一下")
        self.assertEqual(frame["children"][0]["slot"]["value"]["default"], "先想一下")
        self.assertIn("rx-thinking-head", head["attrs"]["class"])
        self.assertIn("rx-thinking-body", frame["children"][0]["attrs"]["class"])

    def test_tool_rows_draw_small_and_muted(self) -> None:
        cases = [
            ({"label": "search · rust", "state": "running"}, [["rx-muted", "text-sm"], ["rx-muted", "text-sm"]]),
            ({"label": "search · rust", "state": "ok", "brief": "三条"}, [["rx-muted", "text-sm"], ["rx-muted", "text-sm"]]),
            ({"label": "search · rust", "state": "error", "brief": "boom"}, [["rx-danger", "text-sm"], ["rx-muted", "text-sm"]]),
        ]
        for data, expected in cases:
            node = dump(chat._tool_node(data, "tool-1"))
            classes = [child["attrs"]["class"] for child in node["children"]]
            self.assertEqual(classes, expected, data)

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
        self.assertIn("空消息", state.status_text)

    def test_send_while_busy_queues_the_next_message_until_the_turn_settles(self) -> None:
        class GatedModel:
            name = "gated"

            def __init__(self) -> None:
                self.started = asyncio.Event()
                self.release = asyncio.Event()
                self.contexts: list[list] = []

            async def reply(self, context):
                self.contexts.append(list(context))
                last = context[-1].text if context else ""
                if last == "first":
                    self.started.set()
                    await self.release.wait()
                yield f"answer:{last}"

        model = GatedModel()
        chat.settings.model_factory = lambda ctx: model
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "first")
            await asyncio.wait_for(model.started.wait(), 2)
            await chat.on_send(ctx, {"data": {"text": "second"}})
            self.assertTrue(state.busy)
            self.assertEqual(state.queue, ["second"])
            self.assertEqual([turn.text for turn in state.turns], ["first"])
            self.assertIn("已排队 1 条", state.status_text)
            model.release.set()
            for _ in range(10):
                task = state.task
                if task is not None and not task.done():
                    await task
                if not state.busy and not state.queue:
                    break

        run_sync(scenario())
        self.assertFalse(state.busy)
        self.assertEqual(state.queue, [])
        self.assertEqual(
            [turn.text for turn in state.turns],
            ["first", "answer:first", "second", "answer:second"],
        )
        self.assertEqual(model.contexts[1][-1].text, "second")

    def test_stop_clears_the_queue_and_does_not_start_the_next_message(self) -> None:
        class GatedModel:
            name = "gated"

            def __init__(self) -> None:
                self.started = asyncio.Event()
                self.release = asyncio.Event()
                self.contexts: list[list] = []

            async def reply(self, context):
                self.contexts.append(list(context))
                last = context[-1].text if context else ""
                if last == "first":
                    self.started.set()
                    await self.release.wait()
                yield f"answer:{last}"

        model = GatedModel()
        chat.settings.model_factory = lambda ctx: model
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "first")
            await asyncio.wait_for(model.started.wait(), 2)
            await chat.on_send(ctx, {"data": {"text": "second"}})
            self.assertEqual(state.queue, ["second"])
            await chat.on_stop(ctx, {})
            self.assertEqual(state.queue, [])
            model.release.set()
            await state.task

        run_sync(scenario())
        self.assertEqual(len(model.contexts), 1)
        self.assertEqual([turn.text for turn in state.turns], ["first", ""])
        self.assertEqual(json.loads(state.turns[-1].views)[-1], {"kind": "stopped"})
        node = dump(chat._message_node(state.turns[-1], "stopped-row"))
        bubble, footer = node["children"]
        self.assertNotIn("⏹", json.dumps(node, ensure_ascii=False))
        self.assertIn("rx-stop-done", json.dumps(footer, ensure_ascii=False))
        self.assertNotIn("rx-icon-stop", json.dumps(bubble, ensure_ascii=False))
        self.assertIn("rx-message-note", json.dumps(footer, ensure_ascii=False))
        self.assertEqual(state.queue, [])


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
