"""Dispatch into the running app's hook table.

The mechanism is reflux's (`reflux.hooks`): order, isolation, exclusivity, the record of what ran. What
these functions add is the app: reSKILL serves one app per process (`reskill.current`), and the code
that fires a point — the agent loop on a worker thread, a provider, an access check — has no reflux
`Context` to take it from.

Nothing registers here. Handlers come in through `api.hook` (the app's own table), and a point with no
handler is simply empty.
"""

from __future__ import annotations

from typing import Any

from reflux.hooks import HookRejected  # noqa: F401 - re-exported: it is the refusal every caller maps

from .. import current

__all__ = ["HookRejected", "dispatch", "dispatch_blocking", "dispatch_first", "hooks"]


def hooks() -> Any:
    """The running app's hook table."""
    return current.hooks()


async def dispatch(
    name: str,
    event: Any,
    *,
    propagate: tuple[type[BaseException], ...] = (),
) -> list[Any]:
    """Run every handler for `name`; a handler that raises is logged and skipped (unless propagated)."""
    return await current.hooks().dispatch(name, event, propagate=propagate)


async def dispatch_first(name: str, event: Any) -> Any | None:
    """Run in order and stop at the first non-`None` answer — "who claims this"."""
    return await current.hooks().dispatch_first(name, event)


def dispatch_blocking(name: str, event: Any, timeout: float = 30.0) -> list[Any]:
    """The one bridge from a worker thread into the handlers, for code with no event loop."""
    return current.hooks().dispatch_blocking(name, event, timeout=timeout)
