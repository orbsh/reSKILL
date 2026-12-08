"""Where a Python skill finds the runtime for the current execution.

The method signature stays ``(args)``: the runtime is ambient, not another parameter every skill has
to thread through. It is set around the method call, so a nested method cannot accidentally use a
form from a different turn.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

__all__ = ["CURRENT_RUNTIME", "ask"]

CURRENT_RUNTIME: ContextVar[Any] = ContextVar("reskill_skill_runtime", default=None)


def ask(
    fields: Any,
    *,
    title: str = "",
    submit: str = "提交",
    timeout: float | None = None,
) -> dict[str, Any]:
    """Render a form into the current turn and block until the user submits it.

    Only a Python skill executed through the reSKILL chat has this runtime. A CLI call, an exported
    classic skill, or a page that calls the provider directly has no delivery to attach the form to;
    the error says so instead of hanging.
    """
    runtime = CURRENT_RUNTIME.get()
    if runtime is None:
        raise RuntimeError(
            "ask() needs a chat skill runtime; this skill is not executing inside a chat turn"
        )
    return runtime.ask(fields, title=title, submit=submit, timeout=timeout)
