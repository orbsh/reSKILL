"""The model seam: SkillForge events become reflux chunks."""

from __future__ import annotations

import unittest

from skillforge.events import RunCompletedEvent, RunContentEvent

from reskill.model import SkillForgeModel, Turn


class FakeAgent:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.kwargs: dict = {}

    async def arun(self, prompt: str, **kwargs):
        self.prompts.append(prompt)
        self.kwargs = kwargs
        yield RunContentEvent("hel")
        yield RunContentEvent("lo")
        yield RunCompletedEvent("hello")


class TestSkillForgeModel(unittest.IsolatedAsyncioTestCase):
    async def test_content_events_become_chunks(self) -> None:
        agent = FakeAgent()
        model = SkillForgeModel(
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
        model = SkillForgeModel(
            factory=lambda **kwargs: agent,
            include_history=True,
        )
        context = [Turn("user", "one"), Turn("assistant", "two"), Turn("user", "three")]
        _ = [chunk async for chunk in model.reply(context)]
        self.assertIn("user: one", agent.prompts[0])
        self.assertIn("assistant: two", agent.prompts[0])
        self.assertTrue(agent.prompts[0].endswith("user: three"))

    async def test_the_last_turn_must_be_the_user(self) -> None:
        model = SkillForgeModel(factory=lambda **kwargs: FakeAgent(), include_history=False)
        chunks = [chunk async for chunk in model.reply([Turn("assistant", "old")])]
        self.assertEqual(chunks, [])
