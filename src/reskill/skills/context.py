"""The object a Python skill method receives when it declares a ``ctx`` parameter.

The name is deliberately small: ``ctx.send_ui(...)`` emits a view into the current conversation;
``ctx.wait_ui(...)`` emits a form and blocks until the user submits it. The implementation lives in
``reskill.skill_runtime`` because only the chat page owns a delivery; this module is just the stable
API a skill imports.

The context is a :class:`SkillExecution`: connection facts (``delivery`` and the metadata the
``context.metadata`` hooks produce from it) exist wherever the connection exists, while the chat UI
bridge (``runtime``) exists only inside an open chat turn. A skill call and an island callback
therefore see the same ``access_token`` and ``user``; only ``send_ui`` / ``wait_ui`` require a turn.
"""

from __future__ import annotations

import inspect
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

__all__ = ["CURRENT_EXECUTION", "SkillCtx", "SkillExecution", "execution_for_connection"]


@dataclass
class SkillExecution:
    """One skill code path: the connection metadata, its delivery, and an optional turn runtime."""

    metadata: dict[str, Any] = field(default_factory=dict)
    delivery: Any = None
    runtime: Any = None


CURRENT_EXECUTION: ContextVar[SkillExecution | None] = ContextVar(
    "reskill_skill_execution", default=None
)


async def execution_for_connection(delivery: Any) -> SkillExecution:
    """Build the execution a skill island callback runs under, from its reflux delivery.

    A UI callback is not inside an LLM turn, so it has no ``ChatSkillRuntime``. Its identity and
    credentials are connection facts: dispatch the same ``context.metadata`` point the chat turn
    dispatches, so every credential-owning extension contributes its key in one place.
    """
    metadata: dict[str, Any] = {}
    app = getattr(delivery, "app", None)
    hooks = getattr(app, "hooks", None)
    dispatch = getattr(hooks, "dispatch", None) if hooks is not None else None
    if callable(dispatch):
        pending = dispatch("context.metadata", delivery, metadata)
        if inspect.isawaitable(pending):
            await pending
    return SkillExecution(metadata=metadata, delivery=delivery)


class SkillCtx:
    """The per-execution context for a Python skill."""

    def __init__(self, execution: SkillExecution | None = None) -> None:
        self._execution = execution

    @property
    def available(self) -> bool:
        """True when this execution has a chat delivery for send_ui/wait_ui."""
        return self._execution is not None and self._execution.runtime is not None

    @property
    def user(self) -> str | None:
        """The account this execution's connection is bound to, or None when anonymous."""
        delivery = self._execution.delivery if self._execution is not None else None
        user = getattr(delivery, "user", None) if delivery is not None else None
        return str(user) if user else None

    @property
    def access_token(self) -> str | None:
        """The business token for this execution's connection or turn, or `None` when none rides.

        The same value a classic skill reads as `CONTEXT_METADATA_ACCESS_TOKEN`, put into the
        metadata by whichever extension owns the login (a verified handshake cookie, today). Absent
        when the connection has no user, and absent for an anonymous callback; a token is not a
        constant.
        """
        if self._execution is None:
            return None
        value = self._execution.metadata.get("access_token")
        return str(value) if value else None

    def _require(self) -> Any:
        runtime = self._execution.runtime if self._execution is not None else None
        if runtime is None:
            raise RuntimeError(
                "ctx.send_ui/wait_ui needs a reSKILL chat runtime; this skill is not executing "
                "inside a chat turn"
            )
        return runtime

    def send_ui(
        self,
        view: Any = None,
        *,
        key: str | None = None,
        props: dict[str, Any] | None = None,
        record: bool = True,
    ) -> Any:
        """Emit one view now; call it as many times as the skill needs.

        ``view`` may be a node / node list, a view reference
        (``{"island": "name", "key": ..., "props": {...}}``), or a registered island component. The
        call returns the runtime's handle/None; it does not wait. ``record=False`` keeps a named
        view live-only: it draws in this turn but is not kept in history.
        """
        return self._require().send_ui(view, key=key, props=props, record=record)

    def wait_ui(
        self,
        view: Any = None,
        *,
        fields: Any = None,
        title: str = "",
        submit: str = "提交",
        timeout: float | None = None,
        key: str | None = None,
        props: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Emit a blocking form and return the submitted values.

        ``fields`` is the convenience form shape (strings or ``{name, label}`` dicts). A node or
        view reference can be passed as ``view`` when the skill wants to own the form markup; the
        runtime attaches the resolver to its sink. On timeout the runtime raises a timeout whose
        message is suitable for the LLM tool result.
        """
        return self._require().wait_ui(
            view,
            fields=fields,
            title=title,
            submit=submit,
            timeout=timeout,
            key=key,
            props=props,
        )
