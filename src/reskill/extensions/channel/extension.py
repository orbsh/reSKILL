"""Channel history extension: a left sidebar of persisted conversations.

The chat page draws the sidebar; this extension owns the backend and the click that switches the
selected channel. The storage choice is configuration, not a page concern:

```toml
[extension.channel]
backend = "sqlite"                    # sqlite (default) or postgres
path = ".reskill/channels.sqlite3"    # sqlite
dsn = "postgresql://..."             # postgres; falls back to [postgres]
```

The list is drawn with the page, so clicking a row changes `ctx.data["channel_id"]`, clears the
live chat state, and redraws `/chat`. The backend returns only the last window of messages; the
page's existing `window` setting still owns how much of a channel is visible.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from reflux import Context
from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill import chat
from reskill.channel import ChannelStore

from .store import build_store

__all__ = ["ChannelConfig", "register", "sidebar"]

store: ChannelStore | None = None


class ChannelConfig(BaseModel):
    """Settings from `[extension.channel]`; `ext.toml` supplies the local defaults."""

    backend: Literal["sqlite", "postgres"] = "sqlite"
    path: str = ".reskill/channels.sqlite3"
    dsn: str = ""
    title_max_chars: int = Field(default=40, ge=1, le=200)


def _open(ctx: Context, channel_id: str) -> None:
    """Select a channel and let the chat page rebuild its state and history."""
    ctx.data["channel_id"] = channel_id
    ctx.data.pop("chat", None)
    ctx.go("/chat")


def _new(ctx: Context) -> None:
    """Create a channel, select it, and redraw the empty conversation."""
    if store is None or not ctx.user:
        return
    channel = store.create(ctx.user)
    _open(ctx, channel.id)


def _row(ctx: Context, channel_id: str, title: str, selected: bool) -> Accrete:
    mark = "›" if selected else " "
    sink = lambda _value: _open(ctx, channel_id)  # noqa: E731 - one closure per row
    return h.frame(
        h.text(mark, variant="muted"),
        h.loom(
            h.button(title or "新对话"),
            sink=sink,
            submit=["button"],
            id=f"channel-button-{channel_id}",
        ),
        horizontal=True,
        id=f"channel-row-{channel_id}",
        grid={"grid-template-columns": "16px 1fr", "gap": "4px"},
    )


def sidebar(ctx: Context) -> Accrete:
    """The left history list. Anonymous connections get a note, not a private list."""
    if store is None or not ctx.user:
        return h.frame(
            h.text("历史对话", variant="heading-2"),
            h.text("登录后查看历史", variant="muted"),
            id="channel-sidebar",
            grid={"gap": "8px", "height": "100%"},
        )

    current = store.ensure(ctx.user)
    selected = ctx.data.get("channel_id")
    if not isinstance(selected, str) or not selected:
        selected = current.id
        ctx.data["channel_id"] = selected
    channels = store.list(ctx.user)
    rows = [_row(ctx, channel.id, channel.title, channel.id == selected) for channel in channels]
    return h.frame(
        h.text("历史对话", variant="heading-2"),
        h.loom(
            h.button("＋ 新对话"),
            sink=lambda _value: _new(ctx),
            submit=["button"],
            id="channel-new",
        ),
        *rows,
        id="channel-sidebar",
        grid={"grid-template-rows": "auto auto 1fr", "gap": "6px", "height": "100%"},
    )


def sidebar_region(ctx: Context, scope: Any, props: dict[str, Any]) -> Accrete:
    """The layout's left-region component: a region is an island with the standard signature."""
    return sidebar(ctx)


def register(api) -> None:
    global store
    config = api.config(ChannelConfig)
    dsn = config.dsn
    if config.backend == "postgres" and not dsn:
        postgres = getattr(api.settings, "postgres", None)
        dsn = getattr(postgres, "conninfo", "") if postgres is not None else ""
    store = build_store(
        config.backend,
        path=config.path,
        dsn=dsn,
        title_max_chars=config.title_max_chars,
    )
    chat.settings.channel_store = store
    # The channel sits in the layout's left region; the chat page no longer owns the sidebar.
    api.region("left", key="channel")(sidebar_region)
