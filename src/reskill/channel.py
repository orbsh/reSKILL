"""Channel history: the conversation list and its messages.

A channel is one persisted conversation. The chat page owns the live UI; this module is the
storage contract that the channel extension implements, so the page never imports a backend.

`ChannelStore` is intentionally synchronous. SQLite is the default local backend; a PostgreSQL
implementation can use the same small surface without teaching the page which SQL it speaks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

__all__ = ["Channel", "ChannelMessage", "ChannelStore"]


@dataclass(frozen=True, slots=True)
class Channel:
    """One conversation in the left-hand history list."""

    id: str
    title: str
    kind: str = "chat"
    task_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChannelMessage:
    """One persisted chat message.

    `views` is the message's data envelope — a JSON list of small dicts the page renders as rows
    (today: one per tool call, `{label, ok, brief}`). It is data, not nodes: the page rebuilds the
    node shape, so a UI change never needs a data migration.

    `meta` is an opaque per-message mapping loaded with the row and handed to chat contributions
    through `MessageRef.meta`. A channel backend that keeps extension data on the message row (for
    example feedback columns read by a rank store) puts it here from the same SELECT; the core
    contract does not name individual extensions. It is not persisted by the page and is dropped
    with the row after rendering.
    """

    role: str
    content: str
    id: str = ""
    views: str = ""
    author: str = ""
    meta: Mapping[str, Any] = field(default_factory=dict)


class ChannelStore(Protocol):
    """What the chat page needs from a channel backend.

    A store may optionally answer two sidebar fast paths: `has_messages(channel_id, user_id) ->
    bool` and `list_for_sidebar(user_id, selected) -> list[Channel]`. The channel extension uses
    them when present (built-in stores and legacy query extensions implement both) so rendering
    the sidebar never probes every conversation one by one.
    """

    def ensure(self, user_id: str) -> Channel:
        """Return the most recent channel for `user_id`, creating one when none exists."""
        ...

    def create(self, user_id: str, title: str = "新对话", *, channel_id: str | None = None) -> Channel:
        """Create a new channel owned by `user_id`; `channel_id` keeps an imported id."""
        ...

    def list(self, user_id: str) -> list[Channel]:
        """Channels owned by `user_id`, newest activity first."""
        ...

    def messages(
        self, channel_id: str, user_id: str, limit: int
    ) -> list[ChannelMessage]:
        """The last `limit` messages in a channel, oldest first."""
        ...

    def append(
        self, channel_id: str, user_id: str, role: str, content: str, views: str = ""
    ) -> None:
        """Append one message and update the channel's activity time/title.

        `views` is the JSON envelope described on `ChannelMessage`; an empty string means the
        message had no rows of its own.
        """
        ...

    def rename(self, channel_id: str, user_id: str, title: str) -> None:
        """Retitle an owned channel; `ValueError` when it is not `user_id`'s."""
        ...

    def delete(self, channel_id: str, user_id: str) -> None:
        """Delete an owned channel and its messages; `ValueError` when it is not `user_id`'s."""
        ...
