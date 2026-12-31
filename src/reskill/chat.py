"""The chat page: conversations per connection, streamed from the agent core.

The page owns layout and slots; the composer is an island so the same form can later be placed in
a message row without a second state system. Messages are rows in a list slot, appended and patched
as the agent streams — the same shape reflux's reference chat uses. A connection may hold several
conversations at once: each channel has its own `Chat`, its own per-turn slots and its own live
row, so an in-flight turn in one conversation never paints over another's page.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from reflux import Context, VirtualSignal
from reflux.logs import event as log_event
from reflux.sdk import h
from reflux.sdk.types import Accrete
from reflux.slots import Slot

from .cards import card_node
from .icons import icon
from .channel import ChannelMessage, ChannelStore
from .core.events import ReasoningContentDeltaEvent, ToolCallCompletedEvent, ToolCallStartedEvent
from .ext.chat_ui import contributions as chat_ui_contributions
from .ingress import ingress
from .model import ReskillModel, Turn
from .skill_runtime import ChatSkillRuntime

__all__ = [
    "Chat",
    "ChatSettings",
    "MessageRef",
    "composer",
    "conversation_window",
    "discard",
    "discard_embedded",
    "embedded_state",
    "on_disconnect",
    "on_embedded_send",
    "on_embedded_stop",
    "on_send",
    "on_stop",
    "page",
    "settings",
    "slot_key_for",
    "state",
]

TEXT_VALUE = "/source/default"
MAX_CHARS = 4096
WINDOW = 12


@dataclass(frozen=True, slots=True)
class MessageRef:
    """What a chat contribution sees of one message: its row, stored id and text.

    `key` is stable for a stored message (`session:message_id`); a live or store-less row falls
    back to its connection-local row id, which extensions persist-bearing features skip.
    """

    row_id: str
    message_id: str | None
    session_id: str
    role: str
    text: str
    live: bool = False
    stopped: bool = False
    meta: Mapping[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        if self.message_id not in (None, ""):
            return f"{self.session_id}:{self.message_id}"
        return self.row_id


def _chat_contributions(ctx: Any, area: str, *args: Any) -> list[Any]:
    """Ask the extensions for one chat surface; each node's closures become preserved landings.

    Contributions run while a row or the composer is built, which may happen on a worker thread
    or during a later slot refresh (not only the page draw). `path="layout"` puts their landing
    names in the table reflux keeps across page turns, because a message row is not re-rendered
    when the page tree is redrawn.
    """
    app = getattr(ctx, "app", None) if ctx is not None else None
    if app is None:
        return []
    out: list[Any] = []
    for fn in chat_ui_contributions(app, area):
        try:
            result = fn(ctx, *args)
        except Exception as error:  # noqa: BLE001 - one extension's defect must not break the row
            log_event(
                "chat.contribution.failed", level="warning", area=area, error=str(error)
            )
            continue
        if result is None:
            continue
        items = result if isinstance(result, (list, tuple)) else [result]
        for node in items:
            if node is None:
                continue
            try:
                out.append(ctx.name_landings(node, path="layout"))
            except Exception as error:  # noqa: BLE001
                log_event(
                    "chat.contribution.failed", level="warning", area=area, error=str(error)
                )
    return out


@dataclass
class ChatSettings:
    """One deployment's choices, injected by the app or a test."""

    model_factory: Callable[[Context], Any] = lambda ctx: default_model(ctx)
    window: int = WINDOW
    max_chars: int = MAX_CHARS
    delay: float = 0.0
    channel_store: ChannelStore | None = None
    channel_view: Callable[[Context], Any] | None = None
    channel_refresh: Callable[[Context], None] | None = None


settings = ChatSettings()


def session_id_for(ctx: Context) -> str:
    """The selected channel, otherwise the user, otherwise this connection."""
    channel_id = ctx.data.get("channel_id")
    if isinstance(channel_id, str) and channel_id:
        return channel_id
    if ctx.user:
        return f"reskill:{ctx.user}"
    session_id = ctx.data.get("session_id")
    if isinstance(session_id, str) and session_id:
        return session_id
    session_id = f"reskill:{ctx.id}"
    ctx.data["session_id"] = session_id
    return session_id


def slot_key_for(session_id: str) -> str:
    """A short, stable namespace for one conversation's per-turn slots and row ids."""
    return hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:8]


def default_model(ctx: Context, session_id: str | None = None) -> ReskillModel:
    """The real model for this connection; tests replace `settings.model_factory`."""
    return ReskillModel(
        user_id=ctx.user,
        session_id=session_id or session_id_for(ctx),
        hooks=ctx.app.hooks,
        ctx=ctx,
    )


@dataclass
class Chat:
    model: Any
    window: int = WINDOW
    delay: float = 0.0
    session_id: str = ""
    slot_key: str = ""
    user_id: str | None = None
    turns: list[Turn] = field(default_factory=list)
    trimmed: int = 0
    total: int = 0
    seq: int = 0
    busy: bool = False
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    # Messages typed while a turn is streaming, sent one at a time after the turn settles.
    queue: list[str] = field(default_factory=list)
    task: Any = None
    messages: Any = None
    live: Live | None = None
    # This conversation's status line; only the selected chat writes it to the shared `status` slot.
    status_text: str = "就绪"
    # Cards this turn's skill drew (`show_table`/`show_chart`): their data rides into the message so
    # history redraws them; the nodes themselves are never stored.
    cards: list[dict[str, Any]] = field(default_factory=list)
    # The model's thinking for the current turn, kept out of the answer text and stored as a views row.
    thinking: str = ""
    # The surface this chat belongs to: the main page owns `messages`/`status`; a task drawer
    # gets its own slot names and connection-data keys so the two streams never paint over each
    # other even when both view the same channel.
    surface: str = "main"
    messages_slot: str = "messages"
    status_slot: str = "status"
    send_slot: str = "chat.send"
    stop_slot: str = "chat.stop"
    data_key: str = "chat"
    messages_key: str = "messages_chat"
    status_key: str = "status_shown"

    def record(self, role: str, text: str, views: str = "") -> Turn:
        turn = Turn(role, text, views)
        self.turns.append(turn)
        self.total += 1
        while len(self.turns) > self.window:
            self.turns.pop(0)
            self.trimmed += 1
        return turn

    def status(self) -> str:
        return f"就绪 · {self.model.name} · {self.total} 轮（窗口 {len(self.turns)}/{self.window}）"


@dataclass
class Live:
    """The assistant row currently being streamed; its text lives in the reply slot."""

    reply: Slot
    views: Slot


_LOCKS_GUARD = threading.Lock()


def _connection_lock(ctx: Context, name: str) -> Any:
    """One reentrant lock per connection and purpose; the guard makes lazy creation atomic."""
    with _LOCKS_GUARD:
        lock = ctx.data.get(name)
        if lock is None:
            lock = threading.RLock()
            ctx.data[name] = lock
        return lock


def _chats_lock(ctx: Context) -> Any:
    return _connection_lock(ctx, "chats_lock")


def _chats(ctx: Context) -> dict[str, Chat]:
    """The conversations this connection has opened, keyed by session id."""
    chats = ctx.data.get("chats")
    if not isinstance(chats, dict):
        chats = {}
        ctx.data["chats"] = chats
    return chats


def _model_for(ctx: Context, session_id: str) -> Any:
    """The model for one chat session; the default factory needs the explicit task channel id."""
    factory = settings.model_factory
    if factory is default_model:
        return default_model(ctx, session_id=session_id)
    return factory(ctx)


def _new_chat(ctx: Context, session_id: str, **fields: Any) -> Chat:
    """Create one conversation and load its visible history from the channel store."""
    chat = Chat(
        model=_model_for(ctx, session_id),
        window=settings.window,
        delay=settings.delay,
        session_id=session_id,
        slot_key=fields.pop("slot_key", slot_key_for(session_id)),
        user_id=ctx.user,
        **fields,
    )
    if settings.channel_store is not None and ctx.user:
        try:
            for message in settings.channel_store.messages(session_id, ctx.user, settings.window):
                chat.record(message.role, message.content, message.views)
        except Exception:
            chat.turns.clear()
            chat.total = 0
        chat.seq = len(chat.turns)
    return chat


def state(ctx: Context) -> Chat:
    """The selected conversation, kept across channel switches until the connection ends."""
    channel_id = ctx.data.get("channel_id")
    if settings.channel_store is not None and ctx.user and not channel_id:
        try:
            channel = settings.channel_store.ensure(ctx.user)
            channel_id = channel.id
            ctx.data["channel_id"] = channel_id
        except Exception:  # a broken backend must not make the chat unusable
            channel_id = None
    session_id = channel_id if isinstance(channel_id, str) and channel_id else session_id_for(ctx)
    chats = _chats(ctx)
    with _chats_lock(ctx):
        chat = chats.get(session_id)
        if chat is None:
            chat = _new_chat(ctx, session_id)
            chats[session_id] = chat
    ctx.data["chat"] = chat
    return chat


def embedded_state(ctx: Context, channel_id: str) -> Chat:
    """Open a fresh embedded chat session for one task channel inside the jobs drawer.

    The embedded surface owns separate message/status slots and a separate Chat identity (its
    slot_key includes the `jobs:` prefix), so it can stream the same channel as the main chat
    page without writing into that page's slots. History is loaded from the channel store, the
    same way the main page opens a session.
    """
    discard_embedded(ctx)
    chat = _new_chat(
        ctx,
        channel_id,
        slot_key=slot_key_for(f"jobs:{channel_id}"),
        surface="jobs",
        messages_slot="jobs.chat.messages",
        status_slot="jobs.chat.status",
        send_slot="jobs.chat.send",
        stop_slot="jobs.chat.stop",
        data_key="jobs_chat",
        messages_key="jobs_messages_chat",
        status_key="jobs_status_shown",
    )
    ctx.data["jobs_chat"] = chat
    ctx.data["jobs_chat_id"] = channel_id
    return chat


def discard_embedded(ctx: Context) -> None:
    """Forget the drawer conversation (closing/switching tasks cancels its in-flight turn)."""
    chat = ctx.data.pop("jobs_chat", None)
    ctx.data.pop("jobs_chat_id", None)
    if isinstance(chat, Chat):
        ctx.data.pop(chat.messages_key, None)
        ctx.data.pop(chat.status_key, None)
        task = getattr(chat, "task", None)
        if task is not None and not task.done():
            task.cancel()


def discard(ctx: Context, session_id: str) -> None:
    """Forget one conversation's live state and cancel its stream (channel deleted/discarded)."""
    with _chats_lock(ctx):
        chats = ctx.data.get("chats")
        chat = chats.pop(session_id, None) if isinstance(chats, dict) else None
        if chat is None:
            legacy = ctx.data.get("chat")
            if isinstance(legacy, Chat) and legacy.session_id == session_id:
                chat = legacy
        if ctx.data.get("chat") is chat:
            ctx.data.pop("chat", None)
        if ctx.data.get("messages_chat") == session_id:
            ctx.data.pop("messages_chat", None)
    task = getattr(chat, "task", None)
    if task is not None and not task.done():
        task.cancel()


def _reply_slot(ctx: Context, chat: Chat, seq: int, leaf: str = "") -> Slot:
    """One per-turn slot of a conversation; the session key keeps two conversations' turns apart."""
    name = f"reply.{chat.slot_key}.{seq}" + (f".{leaf}" if leaf else "")
    return ctx.slot(name)


def _status_node(text: str) -> Accrete:
    """The compact LLM status marker shown on the composer border."""
    if text.startswith("出错"):
        kind, label = "error", "出错"
    elif text.startswith("正在回答"):
        kind, label = "busy", "回答中"
    elif text.startswith("正在停止"):
        kind, label = "busy", "停止中"
    elif text.startswith("已停止"):
        kind, label = "stopped", "已停止"
    elif text.startswith("就绪"):
        kind, label = "ready", "就绪"
    else:
        kind, label = "note", "提示"
    return h.text(
        f"● {label}",
        variant="danger" if kind == "error" else "muted",
        classes=["text-sm", f"rx-status-{kind}"],
    )


def _set_status(ctx: Context, chat: Chat, text: str) -> None:
    """Remember this conversation's status and paint its compact marker when selected."""
    chat.status_text = text
    if ctx.data.get(chat.data_key) is chat:
        ctx.data[chat.status_key] = chat.session_id
        ctx.slot(chat.status_slot).set(_status_node(text))


def row(*children: Accrete, id: str, role: str | None = None) -> Accrete:
    return h.entry(*children, id=id, role=role, classes=["box", "is-card"])


def _assistant_footer(
    row_id: str,
    *,
    live: bool = False,
    stopped: bool = False,
    ctx: Any = None,
    ref: MessageRef | None = None,
) -> Accrete:
    """What sits under the assistant bubble, left to right: copy, stop, then the AI note.

    Extensions may add controls on the right (rank's like / comment area) via `chat.footer`; the
    left group keeps its existing shape when nobody contributes.
    """
    actions: list[Accrete] = [
        h.loom(
            h.button(children=[icon("copy")], classes=["rx-copy", "reflux-copy"]),
            submit=["button"],
        )
    ]
    if live:
        sink = ctx.slot / "chat" / "stop" if ctx is not None else Slot("chat.stop")
        actions.append(
            h.loom(
                h.button(children=[icon("stop")], classes=["rx-stop-icon"]),
                submit=["button"],
                id=f"{row_id}-stop",
                dest={'value': sink},
            )
        )
    elif stopped:
        actions.append(
            h.loom(
                h.button(
                    children=[icon("stop")],
                    classes=["rx-stop-icon", "rx-stop-done"],
                ),
                submit=["button"],
            )
        )
    extra = _chat_contributions(ctx, "message_footer", ref) if ref is not None else []
    note = h.text(
        "本内容由AI生成",
        variant="muted",
        classes=["text-sm", "rx-message-note"],
    )
    if extra:
        return h.frame(
            h.frame(
                h.frame(*actions, classes=["rx-message-actions", "nogrow"]),
                note,
                classes=["rx-message-footer-left"],
            ),
            h.frame(*extra, classes=["rx-message-footer-right"]),
            classes=["rx-message-footer"],
        )
    return h.frame(
        h.frame(*actions, classes=["rx-message-actions", "nogrow"]),
        note,
        classes=["rx-message-footer"],
    )


def _assistant_row(
    bubble: Accrete,
    row_id: str,
    *,
    live: bool = False,
    stopped: bool = False,
    ctx: Any = None,
    ref: MessageRef | None = None,
) -> Accrete:
    """The assistant row: bubble card plus the footer outside it, under the tile template shell."""
    classes = ["rx-message-assistant-row", "reflux-copy-scope"]
    if live:
        classes.append("rx-message-live")
    tail_nodes = _chat_contributions(ctx, "message_tail", ref) if ref is not None else []
    return h.entry(
        bubble,
        _assistant_footer(row_id, live=live, stopped=stopped, ctx=ctx, ref=ref),
        *tail_nodes,
        id=row_id,
        role="assistant",
        classes=classes,
    )


def _message_stopped(item: Any) -> bool:
    """A stopped turn leaves a marker in its views so its row keeps the disabled stop control."""
    raw = getattr(item, "views", "")
    if not raw:
        return False
    try:
        rows = json.loads(raw)
    except ValueError:
        return False
    return isinstance(rows, list) and any(
        isinstance(row, dict) and row.get("kind") == "stopped" for row in rows
    )


def _views(source: Any, *, id: str | None = None) -> Accrete:
    """The rows a message carries (tool statuses, cards): a wrapping row of their own."""
    if isinstance(source, list):
        return h.tiles(*source, id=id, variant="stack", dir="row")
    return h.tiles(id=id, variant="stack", dir="row", slot={'value': source})


def _fallback_rows(chat: Chat) -> list[tuple[str, Turn]]:
    return [(f"turn-{index}", turn) for index, turn in enumerate(chat.turns)]


def _message_rows(ctx: Context, chat: Chat) -> list[tuple[str, Any]]:
    if settings.channel_store is not None and ctx.user and chat.session_id:
        try:
            messages = settings.channel_store.messages(chat.session_id, ctx.user, chat.window)
        except Exception:
            rows: list[tuple[str, Any]] = _fallback_rows(chat)
        else:
            rows = [
                (f"message-{message.id or index}", message)
                for index, message in enumerate(messages)
            ]
    else:
        rows = _fallback_rows(chat)
    if chat.live is not None:
        rows.append((f"live-{chat.slot_key or chat.session_id}-{chat.seq}", chat.live))
    return rows


def _message_node(
    item: Any, row_id: str, *, ctx: Any = None, session_id: str = ""
) -> Accrete:
    """One message row: the turn's views (thinking, tool rows, cards, skill views) then its text.

    The views are the process and the interactions that led to the answer, so they draw above it;
    a form submitted mid-turn stays above the confirmation the model writes afterwards.
    """
    if isinstance(item, Live):
        ref = MessageRef(
            row_id=row_id,
            message_id=None,
            session_id=session_id,
            role="assistant",
            text="",
            live=True,
        )
        bubble = h.frame(
            _views(item.views),
            h.text(format="md", classes=["reflux-copy-text"], slot={'value': item.reply}),
            variant="card",
            classes=["rx-message-assistant"],
        )
        return _assistant_row(bubble, row_id, live=True, ctx=ctx, ref=ref)
    msg_role = getattr(item, "role", "")
    card_role = msg_role if msg_role in ("user", "assistant") else "assistant"
    text = item.content if isinstance(item, ChannelMessage) else item.text
    stored_id: str | None = None
    meta: Mapping[str, Any] = {}
    if isinstance(item, ChannelMessage):
        if item.id not in (None, ""):
            stored_id = str(item.id)
        meta = item.meta or {}
    ref = MessageRef(
        row_id=row_id,
        message_id=stored_id,
        session_id=session_id,
        role=card_role,
        text=text,
        stopped=_message_stopped(item) if card_role == "assistant" else False,
        meta=meta,
    )
    tail = _error_tail(text)
    if tail is not None:
        return _error_row(text[: len(text) - len(tail)], tail, row_id, role=card_role, ctx=ctx)
    # Answers are markdown (fluxen renders `format="md"` through GFM); what the user typed stays
    # literal, so a pasted snippet is not restyled on the way back.
    children: list[Accrete] = []
    extra = _history_views(item, row_id, ctx=ctx)
    if extra is not None:
        children.append(extra)
    answer = h.text(
        text,
        format="md" if msg_role == "assistant" else None,
        classes=["reflux-copy-text"] if card_role == "assistant" else None,
    )
    children.append(answer)
    if card_role == "user":
        return row(*children, id=row_id, role=card_role)
    bubble = h.frame(*children, variant="card", classes=["rx-message-assistant"])
    return _assistant_row(
        bubble, row_id, stopped=ref.stopped, ctx=ctx, ref=ref
    )


ERROR_HEAD = "⚠️ 模型出错"


def _error_tail(text: str) -> str | None:
    """The card a failed turn ends with. A reply that merely mentions the marker mid-sentence — an
    answer *about* the error text — keeps its plain row."""
    tail = text.rsplit("\n\n", 1)[-1].strip()
    return tail if tail.startswith(ERROR_HEAD) else None


def _error_row(
    body: str,
    tail: str,
    row_id: str,
    *,
    role: str = "assistant",
    ctx: Any = None,
) -> Accrete:
    head, _, rest = tail.partition("：")
    children: list[Accrete] = [h.text(head, variant="danger")]
    if rest.strip():
        children.append(h.text(rest.strip()))
    if body.strip():
        children.append(h.text(body.strip()))
    children.append(h.text("这一轮的日志已记录（chat.turn.failed）", variant="muted"))
    bubble = h.frame(
        *children,
        variant="card",
        classes=["rx-message-assistant", "reflux-copy-text"],
    )
    return _assistant_row(bubble, row_id, ctx=ctx)


def _brief(value: Any, limit: int = 80) -> str:
    text = " ".join(("" if value is None else str(value)).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _tool_label(tool: Any) -> str:
    """`name · subject` — the argument a person recognises the call by, when there is one."""
    name = getattr(tool, "tool_name", "") or "tool"
    args = getattr(tool, "tool_args", None)
    if isinstance(args, dict):
        for key in ("skill", "name", "path", "query", "q"):
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                return f"{name} · {value.strip()}"
    return name


def _tool_row(seq: int, index: int) -> str:
    return f"tool-{seq}-{index}"


def _last_line(text: Any, limit: int = 120) -> str:
    """The last non-empty line of a probe body, tail-clipped so a wrapped tail fits one line."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    line = lines[-1] if lines else ""
    return ("…" + line[-limit:]) if len(line) > limit else line


def _tool_preview(data: dict[str, Any]) -> str:
    """The bottom-most line of a tool row: its brief when present, else its label/status."""
    state = str(data.get("state") or "running")
    label = str(data.get("label") or "tool")
    if state == "running":
        return f"🔧 {label} · 调用中…"
    brief = str(data.get("brief") or "").strip()
    if brief:
        return _last_line(brief)
    return f"{'✕' if state == 'error' else '✓'} {label}"


def _thinking_row(seq: int) -> str:
    return f"thinking-{seq}"


def _skill_row(seq: int) -> str:
    return f"skills-{seq}"


def _thinking_node(source: Any, *, preview: Any = None, id: str | None = None) -> Accrete:
    """The model's thinking as a disclosure card: a one-line live preview in the head, full body.

    The head is the click target and shows the latest line (no label); the body owns all thinking
    text. Live updates patch both slots; history rebuilds the same node from the stored string.
    """
    if preview is None:
        preview = _last_line(source) if isinstance(source, str) else ""
    return h.frame(
        h.text(
            format="md",
            variant="muted",
            classes=["text-sm", "rx-thinking-body"],
            slot={'value': source},
        ),
        head=h.frame(
            h.glyph(preset="thinking", classes=["rx-thinking-icon"]),
            h.text(
                format="plain",
                variant="muted",
                live=True,
                classes=["text-sm", "rx-thinking-head"],
                slot={'value': preview},
            ),
            horizontal=True,
            classes=["rx-probe-head"],
        ),
        open={"toggle": False},
        classes=["rx-thinking", "is-card"],
        id=id,
    )


def _skill_node(
    rows: Any = None, *, source: Any = None, preview: Any = "", id: str | None = None
) -> Accrete:
    """The skill/tool calls of one turn as a disclosure card, like the model's thinking.

    The head is the click target showing the latest tool line (no label); the rows live in the
    body. Live updates append to the inner slot and patch the preview; history rebuilds both.
    """
    body = _views(source if source is not None else rows)
    return h.frame(
        body,
        head=h.frame(
            h.glyph(preset="workflow", classes=["rx-skill-icon"]),
            h.text(
                format="plain",
                variant="muted",
                live=True,
                classes=["text-sm", "rx-skill-head"],
                slot={'value': preview},
            ),
            horizontal=True,
            classes=["rx-probe-head"],
        ),
        open={"toggle": False},
        classes=["rx-skill", "is-card"],
        id=id,
    )


def _tool_node(data: dict[str, Any], row_id: str) -> Accrete:
    """One status row from the stored shape: `running`, `ok`, or `error`.

    The action rows draw in the small muted face (`text-sm`, grey) like the model's thinking; a
    failed call keeps the danger tone so the error still stands out.
    """
    state = str(data.get("state") or "running")
    label = str(data.get("label") or "tool")
    if state == "running":
        return h.frame(
            h.text(f"🔧 {label}", variant="muted", classes="text-sm"),
            h.text("调用中…", variant="muted", classes="text-sm"),
            id=row_id,
            variant="tool-row",
        )
    failed = state == "error"
    return h.frame(
        h.text(
            f"{'✕' if failed else '✓'} {label}",
            variant="danger" if failed else "muted",
            classes="text-sm",
        ),
        h.text(str(data.get("brief") or ""), variant="muted", classes="text-sm"),
        id=row_id,
        variant="tool-row",
    )


def _tool_data(tool: Any, state: str) -> dict[str, Any]:
    return {
        "label": _tool_label(tool),
        "state": state,
        "brief": _brief(getattr(tool, "result", "")),
    }


def _views_json(chat: Chat, calls: list[dict[str, Any]], *, stopped: bool = False) -> str:
    """What the message keeps: the model's thinking, finished tool calls, then the cards the skill drew.

    A card is data (`kind` plus what that kind needs), so history redraws it with the running build.
    A stopped turn adds a `stopped` marker so its footer keeps the disabled stop control in place.
    """
    finished = [call for call in calls if call.get("state") != "running"]
    thinking = [{"kind": "thinking", "text": chat.thinking}] if chat.thinking else []
    rows = thinking + finished + list(chat.cards)
    if stopped:
        rows.append({"kind": "stopped"})
    return json.dumps(rows, ensure_ascii=False) if rows else ""


def _history_views(item: Any, row_id: str, *, ctx: Any = None) -> Accrete | None:
    raw = getattr(item, "views", "")
    if not raw:
        return None
    try:
        rows = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    nodes: list[Accrete] = []
    tools: list[Accrete] = []
    last_tool: dict[str, Any] | None = None

    def flush_tools() -> None:
        nonlocal last_tool
        if tools:
            preview = _tool_preview(last_tool) if last_tool is not None else ""
            nodes.append(
                _skill_node(list(tools), preview=preview, id=f"{row_id}-skills-{len(nodes)}")
            )
            tools.clear()
            last_tool = None

    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        if row.get("kind") == "stopped":
            continue
        if row.get("kind") == "thinking":
            flush_tools()
            text = str(row.get("text") or "")
            nodes.append(
                _thinking_node(text, preview=_last_line(text), id=f"{row_id}-thinking-{index}")
            )
        elif row.get("kind"):
            flush_tools()
            card = card_node(row, id=f"{row_id}-card-{index}", ctx=ctx)
            if card is not None:
                nodes.append(card)
        else:
            last_tool = row
            tools.append(_tool_node(row, f"{row_id}-tool-{index}"))
    flush_tools()
    # A mix of tool rows and product cards: the same wrapping row the live turn uses.
    return _views(nodes, id=f"{row_id}-views") if nodes else None


def _messages_lock(ctx: Context) -> Any:
    """Serialize writes to the shared message slot; a background turn may finish on another thread."""
    return _connection_lock(ctx, "messages_lock")


def _bind_messages(ctx: Context, chat: Chat) -> Any:
    """Bind the message list to its backend; a channel switch refreshes the existing slot owner.

    `VirtualSignal.bind` replaces the closures of the object already holding the slot name, so the
    selected conversation must be recorded beside the slot — another Chat's handle is not evidence
    that the slot draws that Chat's rows.
    """
    with _messages_lock(ctx):
        signal = VirtualSignal(
            load=lambda: _message_rows(ctx, chat),
            render=lambda item, row_id: _message_node(
                item, row_id, ctx=ctx, session_id=chat.session_id
            ),
        )
        bound = signal.bind(ctx.slot(chat.messages_slot))
        chat.messages = bound
        ctx.data[chat.messages_key] = chat.session_id
        return bound


def _refresh_messages(ctx: Context, chat: Chat) -> None:
    """Bring the visible list up to date, only while this conversation is still the selected one."""
    if ctx.data.get(chat.data_key) is not chat:
        return
    with _messages_lock(ctx):
        if chat.messages is None or ctx.data.get(chat.messages_key) != chat.session_id:
            _bind_messages(ctx, chat)
        else:
            chat.messages.refresh()


def _composer_form(ctx: Context, chat: Chat) -> Accrete:
    """The composer markup shared by the main page island and an embedded conversation window."""
    extras: list[Any] = []
    prefix: list[Any] = []
    app = getattr(ctx, "app", None)
    if app is not None and chat_ui_contributions(app, "composer"):
        extras = _chat_contributions(ctx, "composer", chat)
    if app is not None and chat_ui_contributions(app, "composer_prefix"):
        prefix = _chat_contributions(ctx, "composer_prefix", chat)
    # The field box's internal prefix (left of the editable hole) holds extension controls such as
    # the image upload button; wrapping the hole with them keeps the `.stack` trait's row intact.
    content = h.frame(*prefix, h.input(), classes=["rx-composer-content"]) if prefix else h.input()
    return h.frame(
        h.loom(
            h.input(
                tag="text",
                id="composer",
                multiline=True,
                children=[
                    # `stack` is fluxen's responsive input-template trait (ADR 0101): one row
                    # with the textarea and the `stack-actions` group wide enough, content above
                    # and the button group below under the box's 24rem breakpoint. Extension
                    # contributions (the candidate picker, fluxen ADR 0107) sit before the field
                    # box, above it; product CSS draws the `.rx-composer-field` frame as the visible
                    # box so the suggestions stay outside it, and `composer_prefix` nodes sit
                    # inside the box left of the hole (the box's internal prefix).
                    *extras,
                    h.frame(
                        content,
                        h.frame(
                            h.button("发送"),
                            classes=["stack-actions", "gap-md"],
                        ),
                        classes=["stack", "gap-md", "rx-composer-field"],
                        head=h.frame(
                            id="composer-status",
                            slot={'value': ctx.slot(chat.status_slot)},
                        ),
                        head_pos={"h": "left", "v": "top"},
                    ),
                ],
                slot={'placeholder': "回答逐块流出，可停止；模型失败显示为一条消息。"},
            ),
            submit=["enter", "button"],
            reset="clear",
            id="send",
            dest={'value': ctx.slot(chat.send_slot)},
        ),
        id="composer-row",
    )


def composer(scope: Any, props: dict[str, Any]) -> Accrete:
    """The composer island: one box holding the textarea and both buttons."""
    ctx = scope.ctx
    return _composer_form(ctx, state(ctx))


def conversation_window(ctx: Context, chat: Chat) -> Accrete:
    """The message stream + composer for an embedded conversation (reuses the main chat styles)."""
    _bind_messages(ctx, chat)
    if ctx.data.get(chat.status_key) != chat.session_id:
        ctx.data[chat.status_key] = chat.session_id
        ctx.slot(chat.status_slot).set(_status_node(chat.status_text or chat.status()))
    return h.frame(
        h.tiles(id="messages", variant="chat", overflow="grow", slot={'value': ctx.slot(chat.messages_slot)}),
        _composer_form(ctx, chat),
        id="chat-main",
        classes=["rx-chat-main", "rx-job-chat-window"],
        resize={"edge": "top", "min": 120, "max": 520},
    )


def page(ctx: Context, match: Any) -> Accrete:
    """The chat page; the composer is placed as an island."""
    slots = ctx.slot
    chat = state(ctx)
    _bind_messages(ctx, chat)
    if ctx.data.get(chat.status_key) != chat.session_id:
        ctx.data[chat.status_key] = chat.session_id
        ctx.slot(chat.status_slot).set(_status_node(chat.status_text or "就绪"))
    sidebar = settings.channel_view(ctx) if settings.channel_view is not None else None
    main = h.frame(
        h.tiles(id="messages", variant="chat", overflow="grow", slot={'value': slots / "messages"}),
        h.island(composer, key="composer"),
        id="chat-main" if sidebar is not None else "chat-page",
        classes=["rx-chat-main"],
    )
    if sidebar is None:
        return main
    return h.frame(
        sidebar,
        main,
        id="chat-page",
        grid={"grid-template-columns": "240px minmax(0, 1fr)", "grid-template-rows": "minmax(0, 1fr)", "height": "100%", "min-height": "0", "gap": "8px"},
    )


def prompt_of(frame: dict) -> str | None:
    data = frame.get("data")
    value = data.get("text") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def _prompt_text(ctx: Context, chat: Chat, frame: dict) -> str | None:
    """The typed text, plus what composer contributions add from the submitted frame.

    A contribution that raises is logged and skipped: one feature's defect must not stop a send.
    """
    text = prompt_of(frame)
    if text is None:
        return None
    app = getattr(ctx, "app", None)
    if app is None:
        return text
    data = frame.get("data") if isinstance(frame, dict) else None
    payload = data if isinstance(data, dict) else {}
    parts: list[str] = []
    for fn in chat_ui_contributions(app, "composer_prompt"):
        try:
            extra = fn(ctx, chat, payload)
        except Exception as error:  # noqa: BLE001 - one extension's defect must not break the send
            log_event(
                "chat.contribution.failed", level="warning", area="composer_prompt", error=str(error)
            )
            continue
        if isinstance(extra, str) and extra.strip():
            parts.append(extra.strip())
    if not parts:
        return text
    head = text.rstrip()
    return "\n\n".join([head, *parts]) if head else "\n\n".join(parts)


def launch(coro: Any) -> Any:
    return asyncio.ensure_future(coro)


def _save(ctx: Context, chat: Chat, role: str, text: str, *, views: str = "") -> None:
    """Persist one message; a storage failure stays a chat failure, not a lost turn."""
    if (not text and not views) or settings.channel_store is None or not ctx.user or not chat.session_id:
        return
    try:
        settings.channel_store.append(chat.session_id, ctx.user, role, text, views)
    except Exception:
        return
    if settings.channel_refresh is not None:
        try:
            settings.channel_refresh(ctx)
        except Exception:
            return


def _saved_message_id(ctx: Context, chat: Chat) -> str | None:
    """The stored id of the message `_save` just appended (None without a store or a user)."""
    store = settings.channel_store
    if store is None or not ctx.user or not chat.session_id:
        return None
    try:
        rows = store.messages(chat.session_id, ctx.user, 1)
    except Exception:
        return None
    if not rows:
        return None
    ident = getattr(rows[-1], "id", None)
    return str(ident) if ident not in (None, "") else None


def _fire_turn_done(ctx: Context, chat: Chat, ref: MessageRef) -> None:
    """Tell the extensions a stored assistant reply just landed; an awaitable runs in background."""
    app = getattr(ctx, "app", None)
    if app is None:
        return
    for fn in chat_ui_contributions(app, "turn_done"):
        try:
            result = fn(ctx, chat, ref)
            if inspect.isawaitable(result):
                launch(result)
        except Exception as error:  # noqa: BLE001 - an observer must not break the turn
            log_event(
                "chat.contribution.failed", level="warning", area="turn_done", error=str(error)
            )


AGENT_MENTION = re.compile(r"(?<![\w@])@agent\b", re.IGNORECASE)


def mentions_agent(text: str) -> bool:
    """Whether a message explicitly addresses the task-channel agent."""
    return bool(AGENT_MENTION.search(text or ""))


def _is_task_channel(channel_id: str) -> bool:
    store = settings.channel_store
    kind = getattr(store, "channel_kind", None) if store is not None else None
    if not callable(kind):
        return False
    try:
        return kind(channel_id) == "task"
    except Exception:
        return False


async def send(ctx: Context, chat: Chat, text: str) -> None:
    if not text.strip():
        _set_status(ctx, chat, "空消息没有发出去")
        return
    if len(text) > settings.max_chars:
        _set_status(ctx, chat, f"太长：{len(text)} 字 > {settings.max_chars} 字上限")
        return
    if _is_task_channel(chat.session_id) and not mentions_agent(text):
        # A task channel is a shared conversation: ordinary human messages are stored and shown
        # without starting an agent turn. Only an explicit @agent mention invokes the model.
        chat.record("user", text)
        _save(ctx, chat, "user", text)
        _refresh_messages(ctx, chat)
        _set_status(ctx, chat, "已发送 · 提及 @agent 才会触发 Agent")
        return
    if chat.busy:
        chat.queue.append(text)
        _set_status(ctx, chat, f"正在回答…（已排队 {len(chat.queue)} 条）")
        return

    chat.busy = True
    chat.stop.clear()
    chat.seq += 1
    seq = chat.seq
    chat.cards = []
    chat.thinking = ""
    chat.record("user", text)
    _save(ctx, chat, "user", text)
    context = list(chat.turns)
    reply = _reply_slot(ctx, chat, seq)
    views = _reply_slot(ctx, chat, seq, "views")
    chat.live = Live(reply, views)
    # A subprocess skill writes into this turn by POSTing to the installed route (DESIGN §8); the
    # binding lives exactly as long as the turn does.
    ingress.bind(ctx.user or "", chat.session_id, seq, views)
    if hasattr(chat.model, "bind_runtime"):
        chat.model.bind_runtime(ChatSkillRuntime(ctx, views, record=chat.cards.append))
    with ctx.turn():
        reply.set(h.text(""))
        _refresh_messages(ctx, chat)
        _set_status(ctx, chat, f"正在回答…（{chat.model.name}）")
    chat.task = launch(stream(ctx, chat, reply, context, seq))


def _fail(
    ctx: Context,
    chat: Chat,
    reply: Slot,
    failure: Exception,
    pieces: list[str],
    seq: int,
    calls: list[dict[str, Any]],
) -> None:
    """A failed turn: the page gets a card, the server log gets the same turn number, so a row and
    its log line match without guessing."""
    detail = f"{ERROR_HEAD}（第 {seq} 轮）：{type(failure).__name__} · {failure}"
    log_event(
        "chat.turn.failed",
        level="error",
        session=chat.session_id,
        user=ctx.user,
        turn=seq,
        kind=type(failure).__name__,
        error=str(failure),
        chars=len("".join(pieces)),
    )
    with ctx.turn():
        reply.patch(TEXT_VALUE, f"\n\n{detail}", op="append")
        _set_status(ctx, chat, f"出错：{type(failure).__name__} · 第 {seq} 轮 · 可以再发一条")
    partial = "".join(pieces)
    text = f"{partial}\n\n{detail}" if partial else detail
    _save(ctx, chat, "assistant", text, views=_views_json(chat, calls))
    # The failed turn joins the window too: the next turn's context says the model broke, and a page
    # without a store still renders the row from `chat.turns`.
    chat.record("assistant", text, _views_json(chat, calls))
    chat.live = None
    _refresh_messages(ctx, chat)


async def _drain_queue(ctx: Context, chat: Chat) -> None:
    """Start the next queued message after the current turn has fully settled."""
    while chat.queue:
        text = chat.queue.pop(0)
        await send(ctx, chat, text)
        if chat.busy:
            return


async def stream(
    ctx: Context,
    chat: Chat,
    reply: Slot,
    context: list[Turn],
    seq: int,
) -> None:
    pieces: list[str] = []
    failure: Exception | None = None
    views = _reply_slot(ctx, chat, seq, "views")
    calls: list[dict[str, Any]] = []
    thinking: list[str] = []
    thinking_slot = _reply_slot(ctx, chat, seq, "thinking")
    thinking_preview = _reply_slot(ctx, chat, seq, "thinking-preview")
    skill_slot = _reply_slot(ctx, chat, seq, "skills")
    skill_preview = _reply_slot(ctx, chat, seq, "skills-preview")
    thinking_started = False
    skill_started = False

    def ensure_skill_group() -> None:
        nonlocal skill_started
        if skill_started:
            return
        skill_started = True
        skill_preview.set(h.text(""))
        views.append(_skill_node(source=skill_slot, preview=skill_preview, id=_skill_row(seq)))
    try:
        async for item in chat.model.reply(context):
            if chat.stop.is_set():
                break
            if isinstance(item, ReasoningContentDeltaEvent):
                piece = item.reasoning_content
                if not piece:
                    continue
                if not thinking_started:
                    thinking_started = True
                    thinking_slot.set(h.text(""))
                    thinking_preview.set(h.text(""))
                    views.append(
                        _thinking_node(thinking_slot, preview=thinking_preview, id=_thinking_row(seq))
                    )
                thinking.append(piece)
                thinking_slot.patch(TEXT_VALUE, piece, op="append")
                thinking_preview.patch(TEXT_VALUE, _last_line("".join(thinking)))
                continue
            if isinstance(item, ToolCallStartedEvent):
                ensure_skill_group()
                calls.append(_tool_data(item.tool, "running"))
                skill_slot.append(_tool_node(calls[-1], _tool_row(seq, len(calls) - 1)))
                skill_preview.patch(TEXT_VALUE, _tool_preview(calls[-1]))
                continue
            if isinstance(item, ToolCallCompletedEvent):
                if not calls:
                    calls.append(_tool_data(item.tool, "running"))
                ensure_skill_group()
                index = len(calls) - 1
                state = "error" if getattr(item, "is_error", False) else "ok"
                calls[index] = _tool_data(item.tool, state)
                # The finished call replaces its started row at the same id: one row per call.
                skill_slot.remove(_tool_row(seq, index))
                skill_slot.append(_tool_node(calls[index], _tool_row(seq, index)))
                skill_preview.patch(TEXT_VALUE, _tool_preview(calls[index]))
                continue
            if not isinstance(item, str):
                continue
            pieces.append(item)
            reply.patch(TEXT_VALUE, item, op="append")
            if chat.delay:
                await asyncio.sleep(chat.delay)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # a model failure is data for the page, not control flow
        failure = exc
    finally:
        chat.busy = False
        chat.thinking = "".join(thinking)
        ingress.unbind(ctx.user or "", chat.session_id, seq)

    if failure is not None:
        _fail(ctx, chat, reply, failure, pieces, seq, calls)
        await _drain_queue(ctx, chat)
        return
    if chat.stop.is_set():
        chat.queue.clear()
        log_event(
            "chat.turn.stopped",
            session=chat.session_id,
            user=ctx.user,
            turn=seq,
            chars=len("".join(pieces)),
        )
        views_json = _views_json(chat, calls, stopped=True)
        with ctx.turn():
            _set_status(ctx, chat, f"已停止 · {chat.total} 轮")
        _save(ctx, chat, "assistant", "".join(pieces), views=views_json)
        chat.record("assistant", "".join(pieces), views_json)
        chat.live = None
        _refresh_messages(ctx, chat)
        return
    text = "".join(pieces)
    views_json = _views_json(chat, calls)
    chat.record("assistant", text, views_json)
    _save(ctx, chat, "assistant", text, views=views_json)
    saved_id = _saved_message_id(ctx, chat)
    chat.live = None
    _refresh_messages(ctx, chat)
    _set_status(ctx, chat, chat.status())
    _fire_turn_done(
        ctx,
        chat,
        MessageRef(
            row_id=f"message-{saved_id}" if saved_id else f"turn-{chat.total - 1}",
            message_id=saved_id,
            session_id=chat.session_id,
            role="assistant",
            text=text,
        ),
    )
    await _drain_queue(ctx, chat)


async def on_send(ctx: Context, frame: dict) -> None:
    chat = state(ctx)
    text = _prompt_text(ctx, chat, frame)
    if text is None:
        _set_status(ctx, chat, "这一帧里没有文本字段")
        return
    await send(ctx, chat, text)


async def on_stop(ctx: Context, frame: dict) -> None:
    chat = state(ctx)
    if not chat.busy:
        _set_status(ctx, chat, "没有正在进行的回答")
        return
    chat.stop.set()
    chat.queue.clear()
    _set_status(ctx, chat, "正在停止…")


async def on_embedded_send(ctx: Context, frame: dict) -> None:
    chat = ctx.data.get("jobs_chat")
    if not isinstance(chat, Chat):
        return
    text = _prompt_text(ctx, chat, frame)
    if text is None:
        _set_status(ctx, chat, "这一帧里没有文本字段")
        return
    await send(ctx, chat, text)


async def on_embedded_stop(ctx: Context, frame: dict) -> None:
    chat = ctx.data.get("jobs_chat")
    if not isinstance(chat, Chat):
        return
    if not chat.busy:
        _set_status(ctx, chat, "没有正在进行的回答")
        return
    chat.stop.set()
    chat.queue.clear()
    _set_status(ctx, chat, "正在停止…")


async def on_disconnect(ctx: Context, frame: dict) -> None:
    chats = ctx.data.get("chats")
    seen: list[Any] = list(chats.values()) if isinstance(chats, dict) else []
    legacy = ctx.data.get("chat")
    if legacy is not None and all(chat is not legacy for chat in seen):
        seen.append(legacy)
    for chat in seen:
        task = getattr(chat, "task", None)
        if task is not None and not task.done():
            task.cancel()
