"""The memory contract, end to end: `memory.open` gives the engine a handle it actually uses."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from typing import Any

from reskill.app import build_app
from reskill.core.config import LLMConfig
from reskill.core.engine import create_agent
from reskill.model import ReskillModel, Turn


class FakeClient:
    """An OpenAI-shaped client that answers one streamed chunk set and records the request."""

    def __init__(self, seen: list[dict[str, Any]], reply: str) -> None:
        self.seen = seen
        self._reply = reply
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs: Any) -> list[Any]:
        self.seen.append(kwargs)
        text = SimpleNamespace(content=self._reply, tool_calls=None, reasoning_content="")
        stop = SimpleNamespace(content=None, tool_calls=None, reasoning_content="")
        return [
            SimpleNamespace(choices=[SimpleNamespace(delta=text, finish_reason=None)]),
            SimpleNamespace(choices=[SimpleNamespace(delta=stop, finish_reason="stop")]),
        ]


class FakeHandle:
    def __init__(self, events: list[tuple]) -> None:
        self.events = events

    def push_user_message(self, session_id: str, content: str) -> None:
        self.events.append(("push", session_id, content))

    def get_context(self, session_id: str) -> list[dict]:
        self.events.append(("context", session_id))
        return [{"role": "system", "content": "记忆：用户叫 Alice"}]

    def write_assistant_message(
        self, session_id: str, content: str, *, turn_id: str | None = None
    ) -> None:
        self.events.append(("write", session_id, content, turn_id))

    def drop_pending(self, session_id: str) -> None:
        self.events.append(("drop", session_id))


class TestMemoryIntegration(unittest.TestCase):
    def _run(self, *, register: bool) -> tuple[list[tuple], list[dict[str, Any]], list[tuple]]:
        app = build_app(auth=False)
        events: list[tuple] = []
        seen: list[dict[str, Any]] = []
        opened: list[tuple] = []
        if register:
            handle = FakeHandle(events)

            @app.hooks.memory.open
            async def open_memory(ctx: Any, session_id: str, user_message: str) -> FakeHandle:
                opened.append((session_id, user_message))
                return handle

        def factory(**kwargs: Any) -> Any:
            agent = create_agent(**kwargs)
            agent._client = FakeClient(seen, "记下了")
            return agent

        model = ReskillModel(
            user_id="u1",
            session_id="s1",
            llm=LLMConfig(model="test-model", api_key="test"),
            hooks=app.hooks,
            include_history=False,
            factory=factory,
        )

        async def scenario() -> list[Any]:
            return [chunk async for chunk in model.reply([Turn("user", "你好")])]

        chunks = asyncio.run(scenario())
        self.assertEqual(chunks, ["记下了"])
        self.assertEqual(opened, [("s1", "你好")] if register else [])
        return events, seen, opened

    def test_the_handle_is_opened_used_and_written(self) -> None:
        events, seen, _ = self._run(register=True)
        self.assertEqual([event[0] for event in events], ["push", "context", "write"])
        self.assertEqual(events[0], ("push", "s1", "你好"))

        # The context the handle returned reached the request …
        contents = [message["content"] for message in seen[0]["messages"]]
        self.assertIn("记忆：用户叫 Alice", contents)
        # … and the pushed user message was not appended a second time.
        self.assertEqual(sum(1 for text in contents if text == "你好"), 0)

        written = events[-1]
        self.assertEqual(written[1], "s1")
        self.assertEqual(written[2], "记下了")
        self.assertTrue(written[3], "the write carries the turn id the rest of the turn uses")

    def test_without_a_handle_the_turn_is_plain(self) -> None:
        events, seen, _ = self._run(register=False)
        self.assertEqual(events, [])
        contents = [message["content"] for message in seen[0]["messages"]]
        self.assertIn("你好", contents)
