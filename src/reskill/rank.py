"""Rank feedback: the storage contract shared by the rank extension and its backends.

Rank is feedback on one stored assistant message by one user: a vote (``up`` / ``down`` / empty)
and one short comment. The built-in backend keeps its own SQLite file; a deployment backend may
keep the same data as extra columns on its channel message row. In that case the channel store
returns the current feedback in ``ChannelMessage.meta[RANK_META_KEY]`` as a mapping
``{"vote": ..., "comment": ...}`` during its normal message SELECT, and the rank store only has to
answer writes (plus ``load_many`` for callers that did not receive it with the message).

Keys are structured: the channel id and the stored message id, plus the user id passed separately
to each method. A column-backed store can update the message row directly; it never parses a
combined string key.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

__all__ = [
    "RANK_META_KEY",
    "Feedback",
    "FeedbackKey",
    "RankStore",
    "feedback_from_meta",
]

#: The key the rank contribution reads under ``ChannelMessage.meta``. A channel store that keeps
#: feedback on the message row returns ``{RANK_META_KEY: {"vote": ..., "comment": ...}}`` in the
#: same SELECT that loads the message; the built-in stores leave ``meta`` empty.
RANK_META_KEY = "rank"


@dataclass(frozen=True, slots=True)
class FeedbackKey:
    """One message's feedback identity: its conversation and stored message id."""

    channel_id: str
    message_id: str


@dataclass(frozen=True, slots=True)
class Feedback:
    """The user's current feedback on a message; empty strings mean no vote / no comment."""

    vote: str = ""
    comment: str = ""


def feedback_from_meta(value: Any) -> Feedback:
    """Read the ``RANK_META_KEY`` payload a channel store returned with a message."""
    if not isinstance(value, Mapping):
        return Feedback()
    vote = str(value.get("vote") or "")
    if vote not in ("up", "down"):
        vote = ""
    comment = str(value.get("comment") or "")
    return Feedback(vote=vote, comment=comment)


class RankStore(Protocol):
    """What the rank extension needs from a storage backend.

    ``load_many`` is the batch read used when a message did not arrive with rank metadata (the
    built-in SQLite store, or a channel backend that keeps only messages); a column-backed channel
    store normally serves reads through ``ChannelMessage.meta`` and implements ``load_many`` for
    the fallback path. ``set_vote`` toggles: the current direction clears, another replaces;
    ``set_comment`` trims and stores the comment while keeping the vote.
    """

    def load_many(
        self, keys: Sequence[FeedbackKey], user_id: str
    ) -> dict[FeedbackKey, Feedback]:
        """Feedback for the given keys owned by ``user_id``; missing keys are omitted."""
        ...

    def set_vote(self, key: FeedbackKey, user_id: str, vote: str) -> Feedback:
        """Set/toggle one vote direction and return the resulting feedback."""
        ...

    def set_comment(self, key: FeedbackKey, user_id: str, comment: str) -> Feedback:
        """Replace the comment on one message and return the resulting feedback."""
        ...
