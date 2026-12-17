"""The blocking skill form: ask() must emit a form before it parks the caller."""

from __future__ import annotations

import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from reflux.sdk import h

from reskill.app import build_app
from reskill.skill_runtime import (
    ChatSkillRuntime,
    UISubmitTimeoutError,
    _field_node,
    _normalise_fields,
)
from reskill.skills import PythonSkillFormat
from reskill.skills.context import SkillCtx, SkillExecution
from tests.fakes import FakeDevice


class TestChatSkillRuntime(unittest.TestCase):
    def test_ask_emits_a_form_and_resumes_after_submit(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        views = ctx.slot("reply.test.views")
        runtime = ChatSkillRuntime(ctx, views)
        answer: list[dict[str, Any]] = []

        def blocking_call() -> None:
            answer.append(runtime.ask(["receiver"], title="收件人"))

        worker = threading.Thread(target=blocking_call)
        worker.start()
        deadline = time.monotonic() + 2
        while not device.landings and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(device.landings, "the form was not emitted before blocking")
        sink = next((fn for fn, _ in device.landings.values()), None)
        self.assertIsNotNone(sink)
        sink({"receiver": "Alice"})
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(answer, [{"receiver": "Alice"}])

    def test_wait_ui_async_waits_without_parking_the_loop(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.test.views"))
        answer: list[dict[str, Any]] = []

        async def asker() -> None:
            answer.append(await runtime.wait_ui_async(fields=["receiver"], title="收件人"))

        async def scenario() -> None:
            task = asyncio.ensure_future(asker())
            deadline = time.monotonic() + 2
            while not device.landings and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(device.landings, "the form was not emitted before the wait")
            sink = next((fn for fn, _ in device.landings.values()), None)
            assert sink is not None
            sink({"receiver": "Alice"})
            await task

        asyncio.run(scenario())
        self.assertEqual(answer, [{"receiver": "Alice"}])

    def test_wait_ui_refuses_to_park_the_loop(self) -> None:
        app = build_app(auth=False)
        ctx = app.context(FakeDevice(path="/chat", app=app))
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.test.views"))

        async def scenario() -> None:
            with self.assertRaises(RuntimeError):
                runtime.wait_ui(fields=["receiver"], timeout=0.1)

        asyncio.run(scenario())

    def test_wait_ui_can_bind_a_skill_owned_form_node(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.test.views"))
        form = h.frame(
            h.loom(
                h.input(tag="name"),
                h.button("OK"),
                sink=lambda value: None,
                submit=["button"],
                id="owned-form",
            ),
            id="owned-frame",
        )
        answer: list[dict[str, Any]] = []

        worker = threading.Thread(target=lambda: answer.append(runtime.wait_ui(view=form, timeout=2)))
        worker.start()
        deadline = time.monotonic() + 2
        while not device.landings and time.monotonic() < deadline:
            time.sleep(0.01)
        sink = next((fn for fn, _ in device.landings.values()), None)
        self.assertIsNotNone(sink)
        sink({"name": "Alice"})
        worker.join(timeout=2)
        self.assertEqual(answer, [{"name": "Alice"}])

    def test_send_ui_emits_immediately_and_can_repeat(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.test.views"))
        runtime.send_ui({"type": "text", "source": {"default": "one"}})
        runtime.send_ui({"type": "text", "source": {"default": "two"}})
        self.assertEqual(len(device.frames), 2)

    def test_wait_ui_times_out_with_an_llm_facing_message(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.test.views"))
        with self.assertRaises(UISubmitTimeoutError) as caught:
            runtime.wait_ui(fields=["receiver"], title="收件人", timeout=0.01)
        self.assertIn("用户没有操作", str(caught.exception))
        self.assertIn("收件人", str(caught.exception))


class TestFormFields(unittest.TestCase):
    """A field names the control it wants: the form draws that one, or refuses to draw."""

    def test_a_plain_name_is_a_text_input(self) -> None:
        node = _field_node(_normalise_fields(["receiver"])[0], "c1")
        self.assertEqual(node.type, "input")
        self.assertEqual(node.tag, "receiver")
        self.assertEqual(node.kind.value, "text")  # no kind means the browser's own text box

    def test_a_picker_draws_a_picker_with_its_candidates(self) -> None:
        field = _normalise_fields(
            [{"name": "palette", "label": "配色", "kind": "picker", "options": ["暖", "冷"]}]
        )[0]
        node = _field_node(field, "c1")
        self.assertEqual(node.type, "picker")
        self.assertEqual(node.kind.root.root.type, "text")
        self.assertEqual(node.kind.root.root.candidates, ["暖", "冷"])

    def test_a_bool_and_a_colour_are_pickers_too(self) -> None:
        bool_node = _field_node(_normalise_fields([{"name": "on", "kind": "bool"}])[0], "c1")
        self.assertEqual(bool_node.kind.root.root.type, "bool")
        self.assertEqual(bool_node.kind.root.root.labels, ["关闭", "开启"])
        colour_node = _field_node(_normalise_fields([{"name": "ink", "kind": "color"}])[0], "c1")
        self.assertEqual(colour_node.kind.root.root.type, "color")

    def test_a_number_and_a_password_stay_inputs(self) -> None:
        for kind in ("number", "password"):
            node = _field_node(_normalise_fields([{"name": "f", "kind": kind}])[0], "c1")
            self.assertEqual(node.type, "input")
            self.assertEqual(node.kind.value, kind)

    def test_an_unknown_kind_is_refused_by_name(self) -> None:
        with self.assertRaises(ValueError) as caught:
            _normalise_fields([{"name": "f", "kind": "slider"}])
        self.assertIn("slider", str(caught.exception))
        self.assertIn("picker", str(caught.exception))

    def test_a_picker_without_options_is_refused(self) -> None:
        with self.assertRaises(ValueError) as caught:
            _normalise_fields([{"name": "p", "kind": "picker"}])
        self.assertIn("options", str(caught.exception))

    def test_the_form_draws_the_control_the_field_asked_for(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.test.views"))
        fields = [
            {"name": "who", "label": "称呼"},
            {"name": "palette", "kind": "picker", "options": ["暖", "冷"]},
        ]
        answer: list[dict[str, Any]] = []

        worker = threading.Thread(
            target=lambda: answer.append(runtime.ask(fields, title="问卷", timeout=2))
        )
        worker.start()
        deadline = time.monotonic() + 2
        while not device.landings and time.monotonic() < deadline:
            time.sleep(0.01)
        sink = next((fn for fn, _ in device.landings.values()), None)
        self.assertIsNotNone(sink)
        sink({"who": "Alice", "palette": "暖"})
        worker.join(timeout=2)
        self.assertEqual(answer, [{"who": "Alice", "palette": "暖"}])


class TestSkillCtxToken(unittest.TestCase):
    """A Python skill reads credentials through `ctx`, independent of the chat turn bridge."""

    def test_the_token_rides_with_the_turn(self) -> None:
        runtime = ChatSkillRuntime(ctx=object(), views=None)
        runtime.metadata = {"access_token": "tok-1"}
        execution = SkillExecution(metadata=runtime.metadata, runtime=runtime)
        self.assertEqual(SkillCtx(execution).access_token, "tok-1")
        self.assertTrue(SkillCtx(execution).available)

    def test_no_token_when_the_turn_has_none(self) -> None:
        runtime = ChatSkillRuntime(ctx=object(), views=None)
        execution = SkillExecution(metadata={}, runtime=runtime)
        self.assertIsNone(SkillCtx(execution).access_token)
        self.assertIsNone(SkillCtx(None).access_token, "no execution, no token")

    def test_a_connection_token_does_not_need_a_chat_turn(self) -> None:
        execution = SkillExecution(metadata={"access_token": "conn-2"})
        ctx = SkillCtx(execution)
        self.assertEqual(ctx.access_token, "conn-2")
        self.assertFalse(ctx.available, "no chat turn, so send_ui/wait_ui stay unavailable")


class TestIslandCallbackContext(unittest.TestCase):
    """An island sink runs with the same connection facts as the skill's @entry calls."""

    def test_a_python_skill_island_callback_sees_the_connection_token_and_user(self) -> None:
        app = build_app(auth=False)

        @app.hooks.context.metadata
        async def hand_over(ctx, metadata) -> None:
            if ctx.user:
                metadata["access_token"] = ctx.cookies.get("sid", "")

        class FakeAPI:
            def island(self, name=None):
                return app.island(name)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cart"
            root.mkdir()
            (root / "skill.py").write_text(
                '''"""Cart skill."""

from reflux.sdk import h
from reskill.skills import Skill, island


class CartSkill(Skill):
    """Add products to a cart."""

    def __init__(self) -> None:
        self.seen: list[dict] = []

    @island("product_card")
    def card(self, scope, props):
        def click(value):
            self.seen.append(
                {
                    "token": self.ctx.access_token,
                    "user": self.ctx.user,
                    "available": self.ctx.available,
                }
            )
            return "clicked"

        return h.frame(
            h.loom(
                h.button("加入购物车"),
                sink=click,
                submit="button",
                id="add-cart",
            ),
            id="card",
        )
''',
                encoding="utf-8",
            )
            loaded = PythonSkillFormat().load(root, api=FakeAPI())
            device = FakeDevice(path="/chat", app=app, headers={"cookie": "sid=tok-42"})
            device.data["user"] = "u42"
            ctx = app.context(device)
            ctx.island(loaded.islands["product_card"], key="card:1", props={})
            sink = next((fn for fn, _auth in device.landings.values()), None)
            self.assertIsNotNone(sink, "the island's closure sink was not named")
            assert sink is not None
            asyncio.run(sink({}))
            self.assertEqual(
                loaded.instance.seen,
                [{"token": "tok-42", "user": "u42", "available": False}],
            )

            anonymous = FakeDevice(path="/chat", app=app)
            anon_ctx = app.context(anonymous)
            anon_ctx.island(loaded.islands["product_card"], key="card:2", props={})
            anon_sink = next((fn for fn, _auth in anonymous.landings.values()), None)
            assert anon_sink is not None
            asyncio.run(anon_sink({}))
            self.assertEqual(
                loaded.instance.seen[-1],
                {"token": None, "user": None, "available": False},
            )


if __name__ == "__main__":
    unittest.main()
