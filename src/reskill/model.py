"""The agent model seam: a conversation in, text chunks out.

reflux's chat page knows nothing about the agent implementation. It sees a `Model` with `reply(context)` and
renders whatever chunks arrive. This module is the only place where that seam meets the agent
engine: `LLMAgent.arun()` yields core events, and each content event becomes one chunk.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from .core.config import AgentConfig, LLMConfig
from .core.config import settings as core_settings
from .core.context import AgentContext
from .core.engine import create_agent
from .core.events import RunContentEvent, ToolCallCompletedEvent

__all__ = ["ReskillModel", "SkillViewsEvent", "Turn"]


@dataclass(frozen=True)
class SkillViewsEvent:
    """A skill result carried frontend nodes; the chat adapter places them."""

    views: list[Any]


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


class ReskillModel:
    """`Model` implementation backed by the local agent engine.

    `factory`, `llm` and `agent_config` are injectable so tests do not need an API key or a running
    extension set. The default factory is the local `reskill.core.engine.create_agent`.
    """

    name = "reskill"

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
        self.llm = llm or core_settings.llm
        self.agent_config = agent_config or core_settings.agent
        self.factory = factory
        # The memory extension can read the session; without it the prompt carries the transcript.
        self.include_history = (
            not core_settings.memory.enabled if include_history is None else include_history
        )
        # Set by the chat page for the current turn. It is deliberately opaque here: the model
        # layer only hands it to the skill execution context; skill/chat knows what it means.
        self.runtime: Any = None

    def bind_runtime(self, runtime: Any) -> None:
        """Attach the per-turn skill runtime (blocking forms and view placement)."""
        self.runtime = runtime

    async def reply(self, context: list[Turn]) -> AsyncIterator[Any]:
        """Yield assistant text, plus skill view events for the chat adapter."""
        if not context or context[-1].role != "user":
            return
        prompt = context[-1].text
        if self.include_history and len(context) > 1:
            prompt = f"{_transcript(context[:-1])}\n\nuser: {prompt}"
        metadata: dict[str, Any] = {}
        if self.runtime is not None:
            metadata["skill_runtime"] = self.runtime
        agent = self.factory(
            llm=self.llm,
            agent_config=self.agent_config,
            context=AgentContext(
                user_id=self.user_id,
                session_id=self.session_id,
                metadata=metadata,
            ),
        )
        async for event in agent.arun(prompt, user_id=self.user_id, session_id=self.session_id):
            if isinstance(event, RunContentEvent) and event.content:
                yield event.content
            elif isinstance(event, ToolCallCompletedEvent):
                views = _views_of(event.tool)
                if views:
                    yield SkillViewsEvent(views)


def _views_of(tool: Any) -> list[Any] | None:
    """Frontend nodes in a skill tool result, or None for every other tool result."""
    result = getattr(tool, "result", None)
    if not isinstance(result, str):
        return None
    try:
        payload = json.loads(result)
    except (TypeError, ValueError):
        return None
    views = payload.get("views") if isinstance(payload, dict) else None
    if not isinstance(views, list) or not views:
        return None
    return views
