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
from reflux import Context, signals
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


def _row(
    ctx: Context,
    item: tuple[str, str, bool],
    row_id: str,
    open_channel: Any,
) -> Accrete:
    channel_id, title, selected = item
    mark = "›" if selected else " "
    sink = lambda _value: open_channel(channel_id)  # noqa: E731 - one closure per row
    return h.frame(
        h.text(mark, variant="muted"),
        h.loom(
            h.button(title or "新对话"),
            sink=sink,
            submit=["button"],
            id=f"channel-button-{channel_id}",
        ),
        horizontal=True,
        id=row_id,
        grid={"grid-template-columns": "16px 1fr", "gap": "4px"},
    )


def _entries(ctx: Context, selected: str) -> list[tuple[str, tuple[str, str, bool]]]:
    if store is None or not ctx.user:
        return []
    rows: list[tuple[str, tuple[str, str, bool]]] = []
    for channel in store.list(ctx.user):
        is_selected = channel.id == selected
        # The keyed list adds/moves/removes; it does not rewrite a row in place. Every displayed
        # field therefore belongs in the key, so a title or marker change is a fresh row.
        row_id = (
            f"channel-row-{channel.id}-{'sel' if is_selected else 'idle'}"
            f"-{abs(hash(channel.title))}"
        )
        rows.append((row_id, (channel.id, channel.title, is_selected)))
    return rows


def _anonymous(ctx: Context) -> Accrete:
    return h.frame(
        h.text("历史对话", variant="heading-2"),
        h.text("登录后查看历史", variant="muted"),
        id="channel-sidebar",
        grid={"gap": "8px", "height": "100%"},
    )


def _refresh(ctx: Context) -> None:
    """Refresh the shell's channel signal after a store change."""
    signal = ctx.data.get("channel_list_signal")
    if isinstance(signal, signals.Signal):
        signal.value = _entries(ctx, str(ctx.data.get("channel_id") or ""))


def sidebar(ctx: Context, scope: Any) -> Accrete:
    """The left history list, bound to a keyed signal in the island's scope.

    The signal is the list; `h.tiles(source=scope / "channels")` renders it. A click updates the
    selected id and then writes the new list to the signal, so the server sends the row diff instead
    of rebuilding the shell. The value lives on the server for this connection (in `ctx.data`).
    """
    if store is None or not ctx.user:
        return _anonymous(ctx)

    current = store.ensure(ctx.user)
    selected = ctx.data.get("channel_id")
    if not isinstance(selected, str) or not selected:
        selected = current.id
        ctx.data["channel_id"] = selected

    channels = signals.Signal([])
    ctx.data["channel_list_signal"] = channels

    def refresh() -> None:
        channels.value = _entries(ctx, str(ctx.data.get("channel_id") or ""))

    def open_channel(channel_id: str) -> None:
        _open(ctx, channel_id)
        refresh()

    def new_channel() -> None:
        _new(ctx)
        refresh()

    channels.keyed(
        lambda item, row_id: ctx.name_landings(
            _row(ctx, item, row_id, open_channel), path="layout"
        )
    ).bind(scope / "channels")

    rows = _entries(ctx, selected)
    if channels.value != rows:
        channels.value = rows

    return h.frame(
        h.text("历史对话", variant="heading-2"),
        h.loom(
            h.button("＋ 新对话"),
            sink=lambda _value: new_channel(),
            submit=["button"],
            id="channel-new",
        ),
        h.tiles(source=scope / "channels", id="channel-list"),
        id="channel-sidebar",
        grid={"grid-template-rows": "auto auto 1fr", "gap": "6px", "height": "100%"},
    )


def sidebar_region(ctx: Context, scope: Any, props: dict[str, Any]) -> Accrete:
    """The layout's left-region component: a region is an island with the standard signature."""
    return sidebar(ctx, scope)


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
    chat.settings.channel_refresh = _refresh
    # The channel sits in the layout's left region; the chat page no longer owns the sidebar.
    api.region("left", key="channel")(sidebar_region)
