"""The chat surfaces an extension contributes to.

The chat page (`reskill/chat.py`) owns the message rows and the composer. A feature that adds
something to those surfaces (a feedback control on the footer, candidate replies under an answer,
a suggestion picker inside the composer template) claims an area here at `register(api)` time; the
chat page asks this table while it draws. Like `regions.py` it is keyed by app, not by module, so
two apps in one process never share contributions.

Areas:

- ``message_footer`` — ``fn(ctx, message) -> nodes``; extra controls on the right side of an
  assistant message's footer (rank's like / comment area).
- ``message_tail`` — ``fn(ctx, message) -> nodes``; blocks drawn under an assistant message row
  (inline next-step suggestions).
- ``composer`` — ``fn(ctx, chat) -> nodes``; nodes placed in the composer input's layout template
  before the field row (a candidate picker driven by ADR 0107 autocomplete).
- ``composer_prefix`` — ``fn(ctx, chat) -> nodes``; nodes placed inside the composer field box,
  before the editable hole (the box's internal prefix, e.g. an image upload button). When any
  contribution exists the hole and the prefix share a ``rx-composer-content`` frame.
- ``composer_prompt`` — ``fn(ctx, chat, data) -> str | None``; extra user prompt text built from
  the composer's submitted fields when the send frame arrives (an upload link appended to the
  typed text).
- ``turn_done`` — ``fn(ctx, chat, message) -> None | Awaitable``; an assistant reply has just been
  saved. A sync callback may return an awaitable for background work (suggestion generation).

A contribution function is synchronous: it builds nodes during the draw. Closure sinks in those
nodes are named by the chat page (or by the extension for late slot writes) under the preserved
landing namespace.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = ["AREAS", "Contribution", "claim", "contributions", "reset"]

AREAS = (
    "message_footer",
    "message_tail",
    "composer",
    "composer_prefix",
    "composer_prompt",
    "turn_done",
)


@dataclass(frozen=True, slots=True)
class Contribution:
    area: str
    fn: Callable[..., Any]


_TABLE: weakref.WeakKeyDictionary[Any, list[Contribution]] = weakref.WeakKeyDictionary()


def claim(app: Any, *, area: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    if area not in AREAS:
        raise ValueError(f"unknown chat area: {area!r}")
    _TABLE.setdefault(app, []).append(Contribution(area=area, fn=fn))
    return fn


def contributions(app: Any, area: str) -> tuple[Callable[..., Any], ...]:
    return tuple(item.fn for item in _TABLE.get(app, ()) if item.area == area)


def reset(app: Any) -> None:
    _TABLE.pop(app, None)
