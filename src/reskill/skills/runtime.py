"""Where a Python skill finds the runtime for the current execution.

The method signature stays ``(args)``: the runtime is ambient, not another parameter every skill has
to thread through. It is set around the method call, so a nested method cannot accidentally use a
form from a different turn.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

__all__ = ["CURRENT_RUNTIME", "ask", "show_chart", "show_image", "show_table"]

CURRENT_RUNTIME: ContextVar[Any] = ContextVar("reskill_skill_runtime", default=None)


def _runtime(caller: str) -> Any:
    runtime = CURRENT_RUNTIME.get()
    if runtime is None:
        raise RuntimeError(
            f"{caller}() needs a chat skill runtime; this skill is not executing inside a chat turn"
        )
    return runtime


def show_table(fields: Any, rows: Any, *, title: str = "") -> Any:
    """Draw a table into the current turn and keep it in the message (its data, not the node)."""
    return _runtime("show_table").show_table(fields, rows, title=title)


def show_chart(spec: dict[str, Any], *, title: str = "", height: str = "260px") -> Any:
    """Draw a g2chart into the current turn and keep it: `spec` is the chart's data."""
    return _runtime("show_chart").show_chart(spec, title=title, height=height)


def show_image(src: str, *, alt: str = "", title: str = "", height: str = "") -> Any:
    """Draw one image into the current turn and keep it: `src` is the data."""
    return _runtime("show_image").show_image(src, alt=alt, title=title, height=height)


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
