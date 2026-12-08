"""扩展事件总线：用户端 RPC（ADR-0011）。

事件名固定为 ``<namespace>:request:<action>`` /
``<namespace>:response:<action>``。扩展只能注册 request，response 由框架生成。
HTTP 与 WebSocket 共用同一个 dispatcher。
"""
from __future__ import annotations

import asyncio
import inspect
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import shortuuid
import structlog

from .hooks import HookRejected

logger = structlog.get_logger(__name__)

_EVENT_RE = re.compile(
    r"^([a-z][a-z0-9_]*):(request|response):([a-z][a-z0-9_]*)$"
)
_RESERVED_NAMESPACES = {"sys", "llm", "session", "chat", "call", "push"}

_SPECIAL_EVENT_CODES = {
    "not_found": 404,
    "unauthorized": 401,
    "forbidden": 403,
    "bad_request": 400,
    "conflict": 409,
    "timeout": 504,
}


class ExtError(Exception):
    """扩展 handler 主动返回的业务错误。"""

    def __init__(self, code: int = 400, message: str = "bad request"):
        super().__init__(message)
        self.code = int(code)
        self.message = message


@dataclass(slots=True)
class RequestInfo:
    """与 Starlette 解耦的请求信息，供登录/登出类扩展读取。"""

    transport: str
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    query: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class SetCookie:
    name: str
    value: str
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ResponseState:
    """HTTP 适配器收集扩展对真实响应头/Cookie 的修改。"""

    headers: dict[str, str] = field(default_factory=dict)
    cookies: list[SetCookie] = field(default_factory=list)
    deleted_cookies: list[str] = field(default_factory=list)


@dataclass(slots=True)
class EventContext:
    """传给 ``api.on(action)`` handler 的请求上下文。"""

    event: str
    namespace: str
    action: str
    payload: dict[str, Any]
    context: Any | None
    binding: Any | None = None
    request: RequestInfo | None = None
    transport: str = "http"
    reply_to: str = ""
    _headers: dict[str, str] = field(default_factory=dict)
    _cookies: list[SetCookie] = field(default_factory=list)
    _deleted_cookies: list[str] = field(default_factory=list)
    _push: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    _response_state: ResponseState | None = None

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None

    @property
    def session_id(self) -> str | None:
        return getattr(self.context, "session_id", None) if self.context else None

    async def adopt(self, session_id: str, reason: str = "event") -> None:
        """切换当前请求/连接的会话（由 SessionBinding 完成完整清理）。"""
        if self.binding is None:
            if self.context is not None:
                self.context.session_id = session_id
            return
        await self.binding.set(session_id, reason)

    def set_header(self, name: str, value: str) -> None:
        if self.transport != "http":
            logger.warning("ext-set-header-ignored", transport=self.transport, header=name)
            return
        self._headers[name] = value
        if self._response_state is not None:
            self._response_state.headers[name] = value

    def set_cookie(self, name: str, value: str, **options: Any) -> None:
        if self.transport != "http":
            logger.warning("ext-set-cookie-ignored", transport=self.transport, cookie=name)
            return
        item = SetCookie(name=name, value=value, options=options)
        self._cookies.append(item)
        if self._response_state is not None:
            self._response_state.cookies.append(item)

    def delete_cookie(self, name: str, **options: Any) -> None:
        if self.transport != "http":
            logger.warning("ext-delete-cookie-ignored", transport=self.transport, cookie=name)
            return
        self._deleted_cookies.append(name)
        if self._response_state is not None:
            self._response_state.deleted_cookies.append(name)

    async def push(self, action: str, data: Any) -> None:
        if self._push is None:
            raise ExtError(400, "当前传输不支持 push")
        if not _EVENT_RE.fullmatch(f"{self.namespace}:response:{action}"):
            raise ExtError(400, f"非法事件名: {action!r}")
        await self._push(
            make_down(
                event=f"{self.namespace}:response:{action}",
                reply_to=None,
                code=200,
                msg="ok",
                data=data,
                session_id=self.session_id,
            )
        )


@dataclass(slots=True)
class EventHandler:
    namespace: str
    action: str
    fn: Callable[[EventContext], Awaitable[Any]]
    ext: str
    fn_name: str = ""
    # 扩展自己声明要记录的内容：请求 payload / 返回数据。
    log_payload: bool = False
    log_result: bool = False


_registry: dict[tuple[str, str], EventHandler] = {}
_namespaces: dict[str, str] = {}


def register_event(
    namespace: str,
    action: str,
    fn: Callable[[EventContext], Awaitable[Any]],
    *,
    ext: str | None = None,
    log_payload: bool = False,
    log_result: bool = False,
) -> None:
    if namespace in _RESERVED_NAMESPACES:
        raise ValueError(f"namespace {namespace!r} 是保留名")
    if not inspect.iscoroutinefunction(fn):
        raise TypeError(f"事件 handler 必须是 async def: {namespace}:request:{action}")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", action):
        raise ValueError(f"非法事件 action: {action!r}")

    key = (namespace, action)
    if key in _registry:
        raise ValueError(
            f"事件 {namespace}:request:{action} 已由 {_registry[key].ext!r} 注册"
        )

    previous = _namespaces.get(namespace)
    if previous is not None and previous != (ext or "<unknown>"):
        raise ValueError(
            f"namespace {namespace!r} 已被扩展 {previous!r} 占用"
        )
    _namespaces[namespace] = ext or "<unknown>"
    _registry[key] = EventHandler(
        namespace=namespace,
        action=action,
        fn=fn,
        ext=ext or "<unknown>",
        fn_name=getattr(fn, "__qualname__", getattr(fn, "__name__", repr(fn))),
        log_payload=log_payload,
        log_result=log_result,
    )


def response_event_name(event: str) -> str:
    """把 ``namespace:request:action`` 映射为 ``namespace:response:action``。"""
    if isinstance(event, str) and ":request:" in event:
        return event.replace(":request:", ":response:", 1)
    return event if isinstance(event, str) else ""


def make_down(
    *,
    event: str,
    reply_to: str | None,
    code: int,
    msg: str,
    data: Any,
    session_id: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "ext",
        "event": event,
        "code": code,
        "msg": msg,
        "data": data,
        "session_id": session_id,
    }
    if reply_to is not None:
        payload["reply_to"] = reply_to
    return payload


def _normalize_code(code: int | str) -> int:
    if isinstance(code, int):
        return code
    return _SPECIAL_EVENT_CODES.get(str(code), 400)


def _brief(value: Any, limit: int = 500) -> Any:
    """把日志里要记录的值压成短文本。"""
    if value is None:
        return None
    try:
        import json

        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - 无法序列化时退回 repr
        text = repr(value)
    return text if len(text) <= limit else f"{text[:limit]}…"


async def dispatch_event(
    event: str,
    *,
    context: Any | None,
    payload: dict[str, Any] | None = None,
    request: RequestInfo | None = None,
    binding: Any | None = None,
    event_id: str | None = None,
    push: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    timeout: float | None = None,
    response_state: ResponseState | None = None,
) -> dict[str, Any]:
    """执行一个 request 事件，返回 response 信封；业务错误也编码在信封里。"""
    from ..config import settings

    reply_to = event_id or f"c-{shortuuid.uuid()[:10]}"
    event_name = event if isinstance(event, str) else ""
    match = _EVENT_RE.fullmatch(event_name)
    if not match or match.group(2) != "request":
        return make_down(
            event=event_name,
            reply_to=reply_to,
            code=404,
            msg=f"未知事件: {event_name!r}",
            data=None,
            session_id=getattr(context, "session_id", None),
        )

    namespace, _, action = match.groups()
    handler = _registry.get((namespace, action))
    if handler is None:
        return make_down(
            event=f"{namespace}:response:{action}",
            reply_to=reply_to,
            code=404,
            msg=f"未知事件: {event}",
            data=None,
            session_id=getattr(context, "session_id", None),
        )

    if payload is not None and not isinstance(payload, dict):
        return make_down(
            event=f"{namespace}:response:{action}",
            reply_to=reply_to,
            code=400,
            msg="payload 必须是 JSON 对象",
            data=None,
            session_id=getattr(context, "session_id", None),
        )

    ev = EventContext(
        event=event,
        namespace=namespace,
        action=action,
        payload=payload or {},
        context=context,
        binding=binding,
        request=request,
        transport=request.transport if request else (binding.transport if binding else "http"),
        reply_to=reply_to,
        _push=push,
        _response_state=response_state,
    )
    timeout = timeout if timeout is not None else settings.extensions.event_timeout
    started = time.perf_counter()
    error = ""

    try:
        result = await asyncio.wait_for(handler.fn(ev), timeout=timeout)
        if isinstance(result, EventResult):
            envelope = make_down(
                event=f"{namespace}:response:{action}",
                reply_to=reply_to,
                code=result.code,
                msg=result.msg,
                data=result.data,
                session_id=getattr(context, "session_id", None),
            )
        else:
            envelope = make_down(
                event=f"{namespace}:response:{action}",
                reply_to=reply_to,
                code=200,
                msg="ok",
                data=result,
                session_id=getattr(context, "session_id", None),
            )
    except ExtError as e:
        envelope = make_down(
            event=f"{namespace}:response:{action}",
            reply_to=reply_to,
            code=e.code,
            msg=e.message,
            data=None,
            session_id=getattr(context, "session_id", None),
        )
    except HookRejected as e:
        envelope = make_down(
            event=f"{namespace}:response:{action}",
            reply_to=reply_to,
            code=_normalize_code(e.code),
            msg=e.message,
            data=None,
            session_id=getattr(context, "session_id", None),
        )
    except TimeoutError:
        error = f"timeout({timeout}s)"
        envelope = make_down(
            event=f"{namespace}:response:{action}",
            reply_to=reply_to,
            code=504,
            msg=f"事件超时（{timeout}s）",
            data=None,
            session_id=getattr(context, "session_id", None),
        )
    except Exception as e:  # noqa: BLE001 - 隔离单个扩展
        error = repr(e)
        envelope = make_down(
            event=f"{namespace}:response:{action}",
            reply_to=reply_to,
            code=500,
            msg="handler error",
            data=None,
            session_id=getattr(context, "session_id", None),
        )

    log = logger.error if envelope["code"] >= 500 else logger.info
    detail: dict[str, Any] = {}
    if handler.log_payload:
        detail["payload"] = _brief(ev.payload)
    if handler.log_result:
        detail["result"] = _brief(envelope.get("data"))
    log(
        "event.done",
        event_name=event_name,
        ext=handler.ext,
        fn=handler.fn_name,
        code=envelope["code"],
        error=error,
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
        **detail,
    )
    return envelope


@dataclass(slots=True)
class EventResult:
    code: int = 200
    msg: str = "ok"
    data: Any = None


def registered_events() -> dict[str, str]:
    """供 /admin/extensions 查看：事件名 -> 扩展名。"""
    return {
        f"{ns}:request:{action}": handler.ext
        for (ns, action), handler in _registry.items()
    }


def snapshot_events() -> tuple[dict[tuple[str, str], EventHandler], dict[str, str]]:
    return dict(_registry), dict(_namespaces)


def restore_events(
    snapshot: tuple[dict[tuple[str, str], EventHandler], dict[str, str]]
) -> None:
    registry, namespaces = snapshot
    _registry.clear()
    _registry.update(registry)
    _namespaces.clear()
    _namespaces.update(namespaces)


def reset_events() -> None:
    """测试用：清空事件注册表。"""
    _registry.clear()
    _namespaces.clear()
