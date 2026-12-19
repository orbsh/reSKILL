"""The model seam: agent-core events become reflux chunks."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from reskill.core.events import (
    ReasoningContentDeltaEvent,
    RunCompletedEvent,
    RunContentEvent,
    ToolCallCompletedEvent,
    ToolCallStartedEvent,
)
from reskill.model import ReskillModel, Turn


class FakeAgent:
    def __init__(self, *events) -> None:
        self.prompts: list[str] = []
        self.kwargs: dict = {}
        self.events = events

    async def arun(self, prompt: str, **kwargs):
        self.prompts.append(prompt)
        self.kwargs = kwargs
        if self.events:
            for event in self.events:
                yield event
            return
        yield RunContentEvent("hel")
        yield RunContentEvent("lo")
        yield RunCompletedEvent("hello")


class TestReskillModel(unittest.IsolatedAsyncioTestCase):
    async def test_content_events_become_chunks(self) -> None:
        agent = FakeAgent()
        model = ReskillModel(
            user_id="u1",
            session_id="s1",
            factory=lambda **kwargs: agent,
            include_history=False,
        )
        chunks = [chunk async for chunk in model.reply([Turn("user", "hi")])]
        self.assertEqual(chunks, ["hel", "lo"])
        self.assertEqual(agent.prompts, ["hi"])
        self.assertEqual(agent.kwargs["user_id"], "u1")
        self.assertEqual(agent.kwargs["session_id"], "s1")

    async def test_history_is_carried_when_memory_is_off(self) -> None:
        agent = FakeAgent()
        model = ReskillModel(
            factory=lambda **kwargs: agent,
            include_history=True,
        )
        context = [Turn("user", "one"), Turn("assistant", "two"), Turn("user", "three")]
        _ = [chunk async for chunk in model.reply(context)]
        self.assertIn("user: one", agent.prompts[0])
        self.assertIn("assistant: two", agent.prompts[0])
        self.assertTrue(agent.prompts[0].endswith("user: three"))

    async def test_tool_events_are_forwarded_between_chunks(self) -> None:
        started = ToolCallStartedEvent(tool=SimpleNamespace(tool_name="search", tool_args={"q": "x"}))
        completed = ToolCallCompletedEvent(
            tool=SimpleNamespace(tool_name="search", tool_args={"q": "x"}, result="ok", is_error=False)
        )
        agent = FakeAgent(RunContentEvent("先"), started, completed, RunContentEvent("后"))
        model = ReskillModel(factory=lambda **kwargs: agent, include_history=False)
        items = [item async for item in model.reply([Turn("user", "hi")])]
        self.assertEqual(
            [type(item) for item in items],
            [str, ToolCallStartedEvent, ToolCallCompletedEvent, str],
        )
        self.assertEqual(items[0], "先")
        self.assertEqual(items[-1], "后")

    async def test_reasoning_deltas_are_forwarded_apart_from_the_answer(self) -> None:
        think = ReasoningContentDeltaEvent("想")
        agent = FakeAgent(think, RunContentEvent("答"))
        model = ReskillModel(factory=lambda **kwargs: agent, include_history=False)
        items = [item async for item in model.reply([Turn("user", "hi")])]
        self.assertIs(items[0], think)
        self.assertEqual(items[1], "答")

    async def test_context_metadata_reaches_the_agent_and_the_runtime(self) -> None:
        """`context.metadata` is a round: what it adds goes to the agent and to `ctx.access_token`."""

        class Hooks:
            async def dispatch(self, name: str, *args):
                assert name == "context.metadata"
                args[1]["access_token"] = "tok-1"
                return []

        agent = FakeAgent()
        runtime = SimpleNamespace()
        handed: list = []
        model = ReskillModel(
            factory=lambda **kwargs: (handed.append(kwargs["context"]), agent)[1],
            include_history=False,
            hooks=Hooks(),
            ctx=object(),
        )
        model.bind_runtime(runtime)
        _ = [chunk async for chunk in model.reply([Turn("user", "hi")])]
        context = handed[0]
        self.assertEqual(context.metadata["access_token"], "tok-1")
        self.assertEqual(runtime.metadata["access_token"], "tok-1")
        self.assertNotIn("skill_runtime", runtime.metadata, "no cycle back to the runtime")
        json.dumps(context.metadata, default=str)  # what a classic skill's CONTEXT_JSON does

    async def test_the_last_turn_must_be_the_user(self) -> None:
        model = ReskillModel(factory=lambda **kwargs: FakeAgent(), include_history=False)
        chunks = [chunk async for chunk in model.reply([Turn("assistant", "old")])]
        self.assertEqual(chunks, [])
