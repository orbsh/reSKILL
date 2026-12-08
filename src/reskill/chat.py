"""The chat page: one conversation per connection, streamed from the agent core.

The page owns layout and slots; the composer is an island so the same form can later be placed in
a message row without a second state system. Messages are rows in a list slot, appended and patched
as the agent streams — the same shape reflux's reference chat uses.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from reflux import Context
from reflux.sdk import h, parse
from reflux.sdk.types import Accrete
from reflux.slots import Slot

from .model import ReskillModel, SkillViewsEvent, Turn
from .skill_runtime import ChatSkillRuntime

__all__ = ["Chat", "ChatSettings", "composer", "on_disconnect", "on_send", "on_stop", "page", "settings", "state"]

TEXT_VALUE = "/source/default"
MAX_CHARS = 4096
WINDOW = 12


@dataclass
class ChatSettings:
    """One deployment's choices, injected by the app or a test."""

    model_factory: Callable[[Context], Any] = lambda ctx: default_model(ctx)
    window: int = WINDOW
    max_chars: int = MAX_CHARS
    delay: float = 0.0


settings = ChatSettings()


def session_id_for(ctx: Context) -> str:
    """A stable session key: the user when signed in, otherwise this connection."""
    if ctx.user:
        return f"reskill:{ctx.user}"
    session_id = ctx.data.get("session_id")
    if isinstance(session_id, str) and session_id:
        return session_id
    session_id = f"reskill:{ctx.id}"
    ctx.data["session_id"] = session_id
    return session_id


def default_model(ctx: Context) -> ReskillModel:
    """The real model for this connection; tests replace `settings.model_factory`."""
    return ReskillModel(user_id=ctx.user, session_id=session_id_for(ctx))


@dataclass
class Chat:
    model: Any
    window: int = WINDOW
    delay: float = 0.0
    session_id: str = ""
    turns: list[Turn] = field(default_factory=list)
    trimmed: int = 0
    total: int = 0
    seq: int = 0
    busy: bool = False
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: Any = None

    def record(self, role: str, text: str) -> Turn:
        turn = Turn(role, text)
        self.turns.append(turn)
        self.total += 1
        while len(self.turns) > self.window:
            self.turns.pop(0)
            self.trimmed += 1
        return turn

    def status(self) -> str:
        return f"就绪 · {self.model.name} · {self.total} 轮（窗口 {len(self.turns)}/{self.window}）"


def state(ctx: Context) -> Chat:
    chat = ctx.data.get("chat")
    session_id = session_id_for(ctx)
    if chat is None or chat.session_id != session_id:
        chat = Chat(
            model=settings.model_factory(ctx),
            window=settings.window,
            delay=settings.delay,
            session_id=session_id,
        )
        ctx.data["chat"] = chat
    return chat


def row(*children: Accrete, id: str) -> Accrete:
    return h.frame(*children, id=id)


def composer(ctx: Context, scope: Any, props: dict[str, Any]) -> Accrete:
    """The composer island: it owns no signals yet, but its scope is the message form's home."""
    return h.frame(
        h.loom(
            h.input(tag="text", id="composer"),
            h.button("发送"),
            sink=ctx.slot / "chat" / "send",
            submit=["enter", "button"],
            reset="clear",
            id="send",
        ),
        h.loom(
            h.button("停止"),
            sink=ctx.slot / "chat" / "stop",
            submit="button",
            id="stop",
        ),
        grid={"grid-template-columns": "1fr auto", "gap": "8px"},
        id="composer-row",
    )


def page(ctx: Context, match: Any) -> Accrete:
    """The chat page; the composer is placed as an island."""
    slots = ctx.slot
    if not ctx.data.get("status_seeded"):
        ctx.data["status_seeded"] = True
        (slots / "status").set(h.text("就绪"))
    return h.frame(
        h.text("对话", variant="heading-1"),
        h.text(source=slots / "status", variant="muted", id="status"),
        h.tiles(source=slots / "messages", id="messages"),
        h.island(composer, key="composer"),
        h.text("回答逐块流出，可停止；模型失败显示为一条消息。", variant="muted"),
        id="chat-page",
        grid={"grid-template-rows": "auto auto 1fr auto auto", "height": "100%", "gap": "8px"},
    )


def prompt_of(frame: dict) -> str | None:
    data = frame.get("data")
    value = data.get("text") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def launch(coro: Any) -> Any:
    return asyncio.ensure_future(coro)


async def send(ctx: Context, chat: Chat, text: str) -> None:
    slots = ctx.slot
    if not text.strip():
        (slots / "status").set(h.text("空消息没有发出去"))
        return
    if len(text) > settings.max_chars:
        (slots / "status").set(h.text(f"太长：{len(text)} 字 > {settings.max_chars} 字上限"))
        return
    if chat.busy:
        (slots / "status").set(h.text("上一条还在流：按「停止」或等它结束"))
        return

    chat.busy = True
    chat.stop.clear()
    chat.seq += 1
    seq = chat.seq
    chat.record("user", text)
    context = list(chat.turns)
    reply = ctx.slot(f"reply.{seq}")
    views = ctx.slot(f"reply.{seq}.views")
    if hasattr(chat.model, "bind_runtime"):
        chat.model.bind_runtime(ChatSkillRuntime(ctx, views))
    with ctx.turn():
        (slots / "messages").append(row(h.text(text), id=f"row-user-{seq}"))
        (slots / "messages").append(
            row(h.text(source=reply), h.tiles(source=views), id=f"row-bot-{seq}")
        )
        reply.set(h.text(""))
        (slots / "status").set(h.text(f"正在回答…（{chat.model.name}）"))
    chat.task = launch(stream(ctx, chat, reply, views, context))


async def stream(
    ctx: Context,
    chat: Chat,
    reply: Slot,
    views: Slot,
    context: list[Turn],
) -> None:
    pieces: list[str] = []
    failure: Exception | None = None
    try:
        async for item in chat.model.reply(context):
            if chat.stop.is_set():
                break
            if isinstance(item, SkillViewsEvent):
                _append_views(ctx, views, item.views)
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

    slots = ctx.slot
    if failure is not None:
        with ctx.turn():
            reply.patch(TEXT_VALUE, f"\n\n⚠️ 模型出错：{failure}", op="append")
            (slots / "status").set(h.text(f"出错：{type(failure).__name__} · 可以再发一条"))
        return
    if chat.stop.is_set():
        with ctx.turn():
            reply.patch(TEXT_VALUE, " ⏹", op="append")
            (slots / "status").set(h.text(f"已停止 · {chat.total} 轮"))
        return
    chat.record("assistant", "".join(pieces))
    (slots / "status").set(h.text(chat.status()))


def _view_node(ctx: Context, view: Any) -> Any:
    """Resolve one view declaration into an ordinary node."""
    if isinstance(view, dict) and isinstance(view.get("island"), str):
        name = view["island"]
        component = ctx.app.islands.get(name)
        if component is None:
            raise KeyError(f"skill view names unknown island {name!r}")
        key = str(view.get("key") or f"skill-view:{name}")
        props = view.get("props")
        return ctx.island(component, key=key, props=props if isinstance(props, dict) else {})
    return parse(view)


def _append_views(ctx: Context, views: Slot, nodes: list[Any]) -> None:
    """Place a skill result's frontend lane in the assistant row."""
    for view in nodes:
        try:
            views.append(_view_node(ctx, view))
        except Exception as exc:  # a bad skill view is data for the page, not a dead connection
            views.append(h.text(f"视图错误：{exc}", variant="danger"))


async def on_send(ctx: Context, frame: dict) -> None:
    text = prompt_of(frame)
    if text is None:
        (ctx.slot / "status").set(h.text("这一帧里没有文本字段"))
        return
    await send(ctx, state(ctx), text)


async def on_stop(ctx: Context, frame: dict) -> None:
    chat = state(ctx)
    if not chat.busy:
        (ctx.slot / "status").set(h.text("没有正在进行的回答"))
        return
    chat.stop.set()
    (ctx.slot / "status").set(h.text("正在停止…"))


async def on_disconnect(ctx: Context, frame: dict) -> None:
    chat = ctx.data.get("chat")
    task = getattr(chat, "task", None) if chat is not None else None
    if task is not None and not task.done():
        task.cancel()
