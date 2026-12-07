"""The SkillForge model seam: a conversation in, text chunks out.

reflux's chat page knows nothing about SkillForge. It sees a `Model` with `reply(context)` and
renders whatever chunks arrive. This module is the only place where that seam meets the agent
engine: `LLMAgent.arun()` yields SkillForge events, and each content event becomes one chunk.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from skillforge.config import AgentConfig, LLMConfig
from skillforge.config import settings as skillforge_settings
from skillforge.context import AgentContext
from skillforge.engine import create_agent
from skillforge.events import RunContentEvent

__all__ = ["SkillForgeModel", "Turn"]


@dataclass(frozen=True)
class Turn:
    """One message the page shows and the model may need to see again."""

    role: str
    text: str


def _transcript(turns: list[Turn]) -> str:
    """A compact history for a deployment without the memory extension.

    With `memory.open` enabled the engine reads history itself; prepending it here would duplicate
    it. Without memory this is the only way the model sees earlier turns.
    """
    lines = [f"{turn.role}: {turn.text}" for turn in turns]
    return "\n".join(lines)


class SkillForgeModel:
    """`Model` implementation backed by SkillForge's `LLMAgent`.

    `factory`, `llm` and `agent_config` are injectable so tests do not need an API key or a running
    extension set. The default factory is the real `skillforge.engine.create_agent`.
    """

    name = "skillforge"

    def __init__(
        self,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        llm: LLMConfig | None = None,
        agent_config: AgentConfig | None = None,
        factory: Callable[..., Any] = create_agent,
        include_history: bool | None = None,
    ) -> None:
        self.user_id = user_id
        self.session_id = session_id
        self.llm = llm or skillforge_settings.llm
        self.agent_config = agent_config or skillforge_settings.agent
        self.factory = factory
        # The memory extension can read the session; without it the prompt carries the transcript.
        self.include_history = (
            not skillforge_settings.memory.enabled if include_history is None else include_history
        )

    async def reply(self, context: list[Turn]) -> AsyncIterator[str]:
        """Yield assistant text as the engine produces it."""
        if not context or context[-1].role != "user":
            return
        prompt = context[-1].text
        if self.include_history and len(context) > 1:
            prompt = f"{_transcript(context[:-1])}\n\nuser: {prompt}"
        agent = self.factory(
            llm=self.llm,
            agent_config=self.agent_config,
            context=AgentContext(user_id=self.user_id, session_id=self.session_id),
        )
        async for event in agent.arun(prompt, user_id=self.user_id, session_id=self.session_id):
            if isinstance(event, RunContentEvent) and event.content:
                yield event.content
