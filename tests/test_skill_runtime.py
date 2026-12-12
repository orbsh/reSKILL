"""The blocking skill form: ask() must emit a form before it parks the caller."""

from __future__ import annotations

import asyncio
import threading
import time
import unittest
from typing import Any

from reflux.sdk import h

from reskill.app import build_app
from reskill.skill_runtime import ChatSkillRuntime, UISubmitTimeoutError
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


if __name__ == "__main__":
    unittest.main()
