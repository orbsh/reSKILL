"""The agent model seam: a conversation in, text chunks out.

reflux's chat page knows nothing about the agent implementation. It sees a `Model` with `reply(context)` and
renders whatever chunks arrive. This module is the only place where that seam meets the agent
engine: `LLMAgent.arun()` yields core events, and each content event becomes one chunk.
"""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from .core.config import AgentConfig, LLMConfig
from .core.config import settings as core_settings
from .core.context import AgentContext
from .core.engine import create_agent
from .core.events import (
    ReasoningContentDeltaEvent,
    RunContentEvent,
    ToolCallCompletedEvent,
    ToolCallStartedEvent,
)

__all__ = ["ReskillModel", "Turn"]


@dataclass(frozen=True)
class Turn:
    """One message the page shows and the model may need to see again.

    `views` is the same data envelope `ChannelMessage` carries (tool rows, JSON); the model never
    reads it — it exists so a page without a store still draws the rows it streamed.
    """

    role: str
    text: str
    views: str = ""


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
        hooks: Any = None,
        ctx: Any = None,
    ) -> None:
        self.user_id = user_id
        self.session_id = session_id
        self.llm = llm or core_settings.llm
        self.agent_config = agent_config or core_settings.agent
        self.factory = factory
        # The app's hook table, handed to the engine at construction (ADR 0008): the agent's points
        # are fired on it, not on a process-wide pointer.
        self.hooks = hooks
        # The connection this model answers for. The handshake's facts live here (a cookie the site
        # set, a header), and that is where a login extension reads the credential a skill needs;
        # the model itself never looks inside, it only hands the context to `context.metadata`.
        self.ctx = ctx
        # The memory extension can read the session; without it the prompt carries the transcript.
        self.include_history = (
            not core_settings.memory.enabled if include_history is None else include_history
        )
        # Set by the chat page for the current turn. It is deliberately opaque here: the model
        # layer only hands it to the skill execution context; skill/chat knows what it means.
        self.runtime: Any = None

    def bind_runtime(self, runtime: Any) -> None:
        """Attach the per-turn skill runtime (`ctx.send_ui` and blocking forms)."""
        self.runtime = runtime

    async def reply(self, context: list[Turn]) -> AsyncIterator[Any]:
        """Yield assistant text chunks, thinking deltas, and tool-call events between them.

        The tool events carry the same objects the engine built (`tool_name`, `tool_args`, `result`,
        `is_error`); the chat page renders them as status rows. A `ReasoningContentDeltaEvent` is the
        model's own thinking, kept apart from the answer text so the page can style and store it on
        its own. Handing the events over as objects rather than pre-made nodes keeps this layer
        ignorant of the UI.
        """
        if not context or context[-1].role != "user":
            return
        prompt = context[-1].text
        if self.include_history and len(context) > 1:
            prompt = f"{_transcript(context[:-1])}\n\nuser: {prompt}"
        metadata: dict[str, Any] = {}
        # What rides into the turn: the extensions that own a credential put it here (the login
        # extension hands over the token it verified the connection with: a cookie, a header — facts
        # of the handshake, which is why the handler is handed the connection and not the agent).
        if self.hooks is not None and self.ctx is not None:
            await self.hooks.dispatch("context.metadata", self.ctx, metadata)
        # Tell subprocess skills where this deployment lives: the handshake's Host (or the
        # configured `skills.base_url`) becomes RESKILL_BASE_URL / RESKILL_INGRESS_URL in their env.
        base_url = core_settings.skills.base_url
        if not base_url and self.ctx is not None:
            headers = dict(getattr(self.ctx, "headers", {}) or {})
            host = headers.get("host") or headers.get("Host")
            if host:
                scheme = headers.get("x-forwarded-proto") or "http"
                base_url = f"{scheme}://{host}"
        if base_url:
            metadata["base_url"] = str(base_url).rstrip("/")
        if self.runtime is not None:
            # The runtime reads the same extras through `ctx.access_token`. A COPY, not the mapping
            # itself: `skill_runtime` is added to that one right below and points back here, so
            # sharing it would be a cycle — and a cycle is not JSON, which is what a classic skill's
            # `CONTEXT_JSON` is made of (`skills/classic.py`).
            self.runtime.metadata = dict(metadata)
            metadata["skill_runtime"] = self.runtime
        agent = self.factory(
            llm=self.llm,
            agent_config=self.agent_config,
            context=AgentContext(
                user_id=self.user_id,
                session_id=self.session_id,
                metadata=metadata,
            ),
            hooks=self.hooks,
        )
        # `LLMAgent.arun` is a coroutine that hands back the event generator, so it is awaited first —
        # a factory may also return something whose `arun` is a generator outright.
        stream = agent.arun(prompt, user_id=self.user_id, session_id=self.session_id)
        if inspect.isawaitable(stream):
            stream = await stream
        async for event in stream:
            if isinstance(event, RunContentEvent) and event.content:
                yield event.content
            elif isinstance(event, ReasoningContentDeltaEvent) and event.reasoning_content:
                yield event
            elif isinstance(event, (ToolCallStartedEvent, ToolCallCompletedEvent)):
                yield event
