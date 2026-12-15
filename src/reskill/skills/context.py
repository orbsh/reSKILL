"""The object a Python skill method receives when it declares a ``ctx`` parameter.

The name is deliberately small: ``ctx.send_ui(...)`` emits a view into the current conversation;
``ctx.wait_ui(...)`` emits a form and blocks until the user submits it. The implementation lives in
``reskill.skill_runtime`` because only the chat page owns a delivery; this module is just the stable
API a skill imports.
"""

from __future__ import annotations

from typing import Any

__all__ = ["SkillCtx"]


class SkillCtx:
    """The per-execution UI context for a Python skill."""

    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime

    @property
    def available(self) -> bool:
        """True when this execution has a chat delivery for send_ui/wait_ui."""
        return self._runtime is not None

    @property
    def access_token(self) -> str | None:
        """The business token for this turn, or `None` when none rides with it.

        The same value a classic skill reads as `CONTEXT_METADATA_ACCESS_TOKEN`, put into the turn's
        metadata by whichever extension owns the login (a verified handshake cookie, today). Absent
        when the connection has no user, and outside a chat turn — a token is not a constant.
        """
        if self._runtime is None:
            return None
        value = getattr(self._runtime, "metadata", {}).get("access_token")
        return str(value) if value else None

    def _require(self) -> Any:
        if self._runtime is None:
            raise RuntimeError(
                "ctx.send_ui/wait_ui needs a reSKILL chat runtime; this skill is not executing "
                "inside a chat turn"
            )
        return self._runtime

    def send_ui(
        self,
        view: Any = None,
        *,
        key: str | None = None,
        props: dict[str, Any] | None = None,
    ) -> Any:
        """Emit one view now; call it as many times as the skill needs.

        ``view`` may be a node / node list, a view reference
        (``{"island": "name", "key": ..., "props": {...}}``), or a registered island component. The
        call returns the runtime's handle/None; it does not wait.
        """
        return self._require().send_ui(view, key=key, props=props)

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
