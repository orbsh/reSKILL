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

import json
from typing import Any, Literal

from pydantic import BaseModel, Field
from reflux import Context, signals
from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill import chat
from reskill.channel import ChannelStore
from reskill.core.ext.tools import ToolSpec
from reskill.icons import icon

from .contract import ChannelHook
from .store import build_store

__all__ = ["ChannelConfig", "register", "sidebar"]

store: ChannelStore | None = None


class ChannelConfig(BaseModel):
    """Settings from `[extension.channel]`; `ext.toml` supplies the local defaults."""

    backend: Literal["sqlite", "postgres"] = "sqlite"
    path: str = ".reskill/channels.sqlite3"
    dsn: str = ""
    title_max_chars: int = Field(default=40, ge=1, le=200)


def _has_messages(ctx: Context, channel_id: str) -> bool:
    """Whether an owned channel has at least one message; a store error is treated as yes."""
    if store is None or not ctx.user:
        return False
    kind = getattr(store, "channel_kind", None)
    if callable(kind):
        try:
            if kind(channel_id) == "task":
                return True
        except Exception:
            return True
    try:
        check = getattr(store, "has_messages", None)
        if callable(check):
            return bool(check(channel_id, ctx.user))
        return bool(store.messages(channel_id, ctx.user, 1))
    except Exception:
        return True


def _open(ctx: Context, channel_id: str) -> None:
    """Select a channel and let the chat page rebuild its state and history.

    An empty draft is discarded when the user switches away; otherwise every click on another
    conversation would leave another `新对话` row behind.
    """
    current = ctx.data.get("channel_id")
    if current == channel_id:
        return
    if (
        isinstance(current, str)
        and current
        and current != channel_id
        and store is not None
        and ctx.user
        and not _has_messages(ctx, current)
    ):
        try:
            store.delete(current, ctx.user)
        except ValueError:
            pass
        chat.discard(ctx, current)
    ctx.data["channel_id"] = channel_id
    ctx.data.pop("chat", None)
    if chat.settings.channel_refresh is not None:
        chat.settings.channel_refresh(ctx)
    ctx.go("/chat")


def _new(ctx: Context) -> None:
    """Create a channel, or keep the current empty draft when there already is one."""
    if store is None or not ctx.user:
        return
    current = ctx.data.get("channel_id")
    if isinstance(current, str) and current and not _has_messages(ctx, current):
        return
    channel = store.create(ctx.user)
    _open(ctx, channel.id)


def _edit_state(ctx: Context) -> tuple[str, str] | None:
    """The row being renamed or about to be deleted: `(mode, channel_id)` or None."""
    value = ctx.data.get("channel_edit")
    if isinstance(value, tuple) and len(value) == 2 and all(isinstance(part, str) for part in value):
        return value
    return None


def _begin_edit(ctx: Context, mode: str, channel_id: str) -> None:
    """Enter a row's edit state and redraw, so the row itself becomes the form."""
    ctx.data["channel_edit"] = (mode, channel_id)
    _repaint(ctx)


def _cancel_edit(ctx: Context) -> None:
    ctx.data.pop("channel_edit", None)
    _repaint(ctx)


def _repaint(ctx: Context) -> None:
    """Refresh the sidebar rows before the page turn, so the outgoing menu has its final list."""
    if chat.settings.channel_refresh is not None:
        chat.settings.channel_refresh(ctx)
    ctx.go("/chat")


def _save_title(ctx: Context, channel_id: str, value: Any) -> None:
    """Commit a rename; an empty title is a cancel, not an unnamed channel."""
    if store is None or not ctx.user:
        return
    title = value.get("title") if isinstance(value, dict) else None
    if isinstance(title, str) and title.strip():
        try:
            store.rename(channel_id, ctx.user, title.strip())
        except ValueError:
            pass
    _cancel_edit(ctx)


def _delete_channel(ctx: Context, channel_id: str) -> None:
    """Delete a channel, then select the next playable conversation immediately."""
    if store is None or not ctx.user:
        return
    selected = ctx.data.get("channel_id") == channel_id
    try:
        store.delete(channel_id, ctx.user)
    except ValueError:
        pass
    chat.discard(ctx, channel_id)
    if selected:
        ctx.data.pop("channel_id", None)
        ctx.data.pop("chat", None)
        try:
            fallback = store.ensure(ctx.user)
        except Exception:
            fallback = None
        if fallback is not None:
            ctx.data["channel_id"] = fallback.id
    _cancel_edit(ctx)


def _then(action: Any, refresh: Any) -> Any:
    """Run a row action, then redraw the list: `ctx.go` redraws the page, not the layout's island."""

    def run(value: Any = None) -> None:
        action(value)
        refresh()

    return run


def _row_menu(ctx: Context, channel_id: str) -> Accrete:
    """The row's hover kebab: one vertical-dots trigger, actions in an anchored popup menu."""
    return h.frame(
        h.loom(
            h.button("重命名", classes=["channel-menu-item"]),
            submit=["button"],
            id=f"channel-rename-{channel_id}",
            dest={'value': lambda _value: _begin_edit(ctx, "rename", channel_id)},
        ),
        h.loom(
            h.button("删除", classes=["channel-menu-item", "channel-menu-delete"]),
            submit=["button"],
            id=f"channel-delete-{channel_id}",
            dest={'value': lambda _value: _begin_edit(ctx, "delete", channel_id)},
        ),
        place="anchor",
        direction={"h": "right", "v": "bottom"},
        dismiss=True,
        open={"toggle": False},
        head=h.loom(
            h.button(children=[icon("kebab")], classes=["channel-menu-button"]),
            submit=["button"],
            id=f"channel-menu-button-{channel_id}",
            dest={'value': lambda _value: None},
        ),
        classes=["channel-menu"],
        id=f"channel-menu-{channel_id}",
    )


def _row(
    ctx: Context,
    item: tuple[str, str, bool, str],
    row_id: str,
) -> Accrete:
    """One row in its three states: a conversation, a rename form, a delete confirmation."""
    channel_id, title, selected, mode = item

    if mode == "rename":
        return h.frame(
            h.loom(
                h.input(
                    tag="title",
                    id=f"channel-title-{channel_id}",
                    slot={'value': {'default': title}},
                ),
                h.button(children=[icon("check")], classes=["channel-icon"]),
                submit=["enter", "button"],
                id=f"channel-save-{channel_id}",
                dest={'value': lambda value: _save_title(ctx, channel_id, value)},
            ),
            h.loom(
                h.button(children=[icon("close")], classes=["channel-icon"]),
                submit=["button"],
                id=f"channel-undo-{channel_id}",
                dest={'value': lambda _value: _cancel_edit(ctx)},
            ),
            horizontal=True,
            id=row_id,
            grid={"grid-template-columns": "minmax(0, 1fr) auto", "gap": "4px"},
        )
    if mode == "delete":
        return h.frame(
            h.text("删除？", variant="muted"),
            h.loom(
                h.button(children=[icon("check")], classes=["channel-icon"]),
                submit=["button"],
                id=f"channel-confirm-{channel_id}",
                dest={'value': lambda _value: _delete_channel(ctx, channel_id)},
            ),
            h.loom(
                h.button(children=[icon("close")], classes=["channel-icon"]),
                submit=["button"],
                id=f"channel-undo-{channel_id}",
                dest={'value': lambda _value: _cancel_edit(ctx)},
            ),
            horizontal=True,
            id=row_id,
            grid={"grid-template-columns": "minmax(0, 1fr) auto auto", "gap": "4px"},
        )

    return h.frame(
        h.text(title or "新对话", classes=["channel-title", "truncate"]),
        _row_menu(ctx, channel_id),
        horizontal=True,
        classes=["is-selected"] if selected else None,
        id=row_id,
        grid={"grid-template-columns": "minmax(0, 1fr) auto", "gap": "4px"},
    )


def _channel_items() -> list[Accrete]:
    """Picker `items`: the fixed menu shell around each option row.

    The nested picker is the hole; its class lands on the row root, so the row content owns the
    title and its kebab menu while the template owns the menu item's chrome.
    """
    return [h.frame(h.picker(classes=["channel-row"]), classes=["channel-row-shell"])]


def _entries(ctx: Context, selected: str) -> list[tuple[str, tuple[str, str, bool, str]]]:
    if store is None or not ctx.user:
        return []
    edit = _edit_state(ctx)
    rows: list[tuple[str, tuple[str, str, bool, str]]] = []
    # A store may answer the sidebar question in one batch (built-in stores and the legacy query
    # extension do); never probe `_has_messages` per row when it cannot — that was an N+1 storm.
    sidebar = getattr(store, "list_for_sidebar", None)
    channels = sidebar(ctx.user, selected) if callable(sidebar) else store.list(ctx.user)
    for channel in channels:
        is_selected = channel.id == selected
        mode = edit[0] if edit is not None and edit[1] == channel.id else ""
        # The keyed list adds/moves/removes; it does not rewrite a row in place. Every displayed
        # field therefore belongs in the key, so a title, a marker or an edit state is a fresh row.
        row_id = (
            f"channel-row-{channel.id}-{'sel' if is_selected else 'idle'}"
            f"-{abs(hash(channel.title))}-{mode or 'idle'}"
        )
        rows.append((row_id, (channel.id, channel.title, is_selected, mode)))
    return rows


def _refresh(ctx: Context) -> None:
    """Refresh the shell's channel signal after a store change."""
    signal = ctx.data.get("channel_list_signal")
    if isinstance(signal, signals.Signal):
        signal.value = _entries(ctx, str(ctx.data.get("channel_id") or ""))


def sidebar(scope: Any, props: dict[str, Any] | None = None) -> Accrete:
    """The left history list, bound to a keyed signal in the island's scope.

    The tree is the same for anonymous and signed-in users: the action button, hint and list are
    slots, and their per-connection seeds (button, hint, rows) are written during the shell draw.
    Reflux buffers those shell writes and emits them as a seed frame after the structure frame, so
    the cached `pure` structure frame stays identical across users. `h.tiles(slot={"value": scope / "channels"})` renders the rows; the value lives on the server for this connection (in `ctx.data`).
    """
    ctx = scope.ctx
    if store is not None and ctx.user:
        current = store.ensure(ctx.user)
        selected = ctx.data.get("channel_id")
        known = {channel.id for channel in store.list(ctx.user)}
        if not isinstance(selected, str) or not selected or selected not in known:
            selected = current.id
            ctx.data["channel_id"] = selected

    channels = signals.Signal([])
    ctx.data["channel_list_signal"] = channels
    row_keys: dict[str, tuple[str, str]] = {}

    def refresh() -> None:
        channels.value = _entries(ctx, str(ctx.data.get("channel_id") or ""))

    def open_channel(channel_id: str) -> None:
        _open(ctx, channel_id)

    def switch_channel(value: Any) -> None:
        key = value.get("channel") if isinstance(value, dict) else value
        found = row_keys.get(str(key)) if isinstance(key, str) else None
        if found is not None and not found[1]:
            open_channel(found[0])

    def new_channel() -> None:
        _new(ctx)

    actions_name = (scope / "channel-actions").name
    hint_name = (scope / "channel-hint").name

    def render_row(item: tuple[str, str, bool, str], row_id: str) -> Accrete:
        row_keys[row_id] = (item[0], item[3])
        return ctx.name_landings(_row(ctx, item, row_id), path="layout")

    channels.keyed(render_row).bind(scope / "channels")

    if store is not None and ctx.user:
        actions = h.loom(
            h.button(children=[icon("plus")], classes=["channel-icon"]),
            submit=["button"],
            id="channel-new",
            dest={'value': lambda _value: new_channel()},
        )
        ctx.slot(actions_name).set(ctx.name_landings(actions, path="layout"))
        rows = _entries(ctx, str(ctx.data.get("channel_id") or ""))
        if channels.value != rows:
            channels.value = rows
    else:
        ctx.slot(hint_name).set(h.text("登录后查看历史", variant="muted"))

    return h.frame(
        h.frame(id="channel-actions", slot={'value': scope / "channel-actions"}),
        h.text(variant="muted", id="channel-hint", slot={'value': scope / "channel-hint"}),
        h.loom(
            h.picker(
                tag="channel",
                roles=_channel_items(),
                id="channel-list",
                slot={'options': scope / "channels"},
            ),
            submit=["change"],
            id="channel-switch",
            dest={'value': switch_channel},
        ),
        id="channel-sidebar",
        grid={"grid-template-rows": "auto auto 1fr", "gap": "4px", "height": "100%"},
    )


def sidebar_region(scope: Any, props: dict[str, Any]) -> Accrete:
    """The layout's left-region component: a region is an island with the standard signature."""
    return sidebar(scope)


def register(api) -> None:
    global store
    api.hooks.extend("channel", ChannelHook)
    config = api.config(ChannelConfig)

    @api.hooks.channel.store(priority=1000)
    async def default_store() -> ChannelStore:
        """The built-in store, used when no query extension registers a higher-priority provider."""
        dsn = config.dsn
        if config.backend == "postgres" and not dsn:
            postgres = getattr(api.settings, "postgres", None)
            dsn = getattr(postgres, "conninfo", "") if postgres is not None else ""
        return build_store(
            config.backend,
            path=config.path,
            dsn=dsn,
            title_max_chars=config.title_max_chars,
        )

    async def bind_store() -> None:
        global store
        found = await api.hooks.channel.store[()]
        if found is None:
            raise RuntimeError("channel.store returned no store")
        store = found
        chat.settings.channel_store = store

    def close_store() -> None:
        close = getattr(store, "close", None)
        if callable(close):
            close()

    # The provider is resolved on startup (after every enabled extension is loaded), so a query
    # extension may be listed after this one and the UI still finds its synchronous store.
    api.app.startup(bind_store)
    api.app.shutdown(close_store)
    chat.settings.channel_refresh = _refresh
    # The channel is an inset region inside the layout's one body card; CSS shows it only on the
    # chat route. It is not a separate shell card.
    api.region("left", key="channel")(sidebar_region)

    @api.hooks.llm.tools
    async def tools(ctx: Any, agent: Any = None, message: str = "") -> list[ToolSpec]:
        """Built-in tool for the session-title change; supplied with the channel extension."""
        context = getattr(agent, "context", None) or ctx
        user_id = getattr(context, "user_id", None)
        session_id = getattr(context, "session_id", None)
        if store is None or not user_id or not session_id:
            return []

        def set_session_title(args: dict[str, Any]) -> str:
            title = args.get("title")
            if not isinstance(title, str) or not title.strip():
                return json.dumps({"error": "title 不能为空"}, ensure_ascii=False)
            try:
                store.rename(str(session_id), str(user_id), title.strip())
            except Exception as exc:  # noqa: BLE001 - a failed rename is a tool result, not a crash
                return json.dumps({"error": str(exc)}, ensure_ascii=False)
            return json.dumps(
                {"ok": True, "title": title.strip()[: store.title_max_chars]},
                ensure_ascii=False,
            )

        return [
            ToolSpec(
                name="set_session_title",
                description=(
                    "更改当前会话的标题。当对话主题明显变化（例如用户开启了新话题）时调用；"
                    "标题要简短，不要每轮都修改。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "新的会话标题（简短）"},
                    },
                    "required": ["title"],
                },
                handler=set_session_title,
            )
        ]

    @api.hooks.llm.system_prompt
    async def system_prompt(ctx: Any, agent: Any = None, message: str = "") -> str:
        context = getattr(agent, "context", None) or ctx
        if store is None or not getattr(context, "user_id", None) or not getattr(
            context, "session_id", None
        ):
            return ""
        return (
            "如果当前对话的主题发生明显变化（例如用户开始了新话题），"
            "可以调用 set_session_title 工具把当前会话标题改成一个简短的标题；"
            "只在主题变化时调用，不要每轮都改。"
        )
