"""扩展 hook 注册表与派发（ADR-0011）。

hook 是框架向扩展暴露的生命周期埋点。约定：

- handler 必须是 ``async def``；
- 按 priority 升序执行，同优先级按加载顺序；
- 普通 hook 异常隔离，继续下一个；``HookRejected`` 立即中断；
- ``exclusive=True`` 的 hook 只允许一个 handler（用于替换实现，例如 skill provider）；
  排他性由首次注册声明，后到的排他注册或普通注册都会失败。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import TimeoutError as FutureTimeout
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

# 一次 hook 事件对象（不同族只是字段组合，统一用 dataclass 表示，
# 加字段不破坏已有扩展）。
@dataclass(slots=True)
class SessionEvent:
    context: Any | None
    session_id: str | None = None
    old_session_id: str | None = None
    reason: str = ""

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None

    @property
    def transport(self) -> str | None:
        if not self.context:
            return None
        return self.context.metadata.get("transport")


@dataclass(slots=True)
class ContextEvent:
    context: Any | None
    messages: list[dict]

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None


@dataclass(slots=True)
class TurnEvent:
    context: Any | None
    user_message: str = ""
    content: str = ""
    error: str = ""
    stage: str = ""

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None

    @property
    def session_id(self) -> str | None:
        return getattr(self.context, "session_id", None) if self.context else None


class HookRejected(Exception):  # noqa: N818 - 对外契约名，改名会破坏扩展 API
    """否决型 hook 的显式拒绝（例如 attach 到不存在的会话）。"""

    def __init__(self, code: int | str = 400, message: str = "hook rejected"):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(slots=True)
class HookHandler:
    name: str
    fn: Callable[[Any], Coroutine[Any, Any, Any]]
    priority: int
    ext: str
    fn_name: str = ""
    # 扩展自己声明要记录到日志里的内容：事件字段名 / 是否记录返回值。
    log_fields: tuple[str, ...] = ()
    log_result: bool = False
    # 该 hook 是否只允许一个实现；由首次注册声明，后续注册按它校验。
    exclusive: bool = False


_registry: dict[str, list[HookHandler]] = {}
_loop: asyncio.AbstractEventLoop | None = None
_current_ext: ContextVar[str] = ContextVar("reskill_ext", default="<core>")


def set_current_extension(name: str):
    return _current_ext.set(name)


def reset_current_extension(token) -> None:
    _current_ext.reset(token)


def register_hook(
    name: str,
    fn: Callable[[Any], Coroutine[Any, Any, Any]],
    *,
    priority: int = 100,
    ext: str | None = None,
    exclusive: bool = False,
    log_fields: tuple[str, ...] | list[str] = (),
    log_result: bool = False,
) -> None:
    if not inspect.iscoroutinefunction(fn):
        raise TypeError(f"hook {name!r} handler 必须是 async def: {fn!r}")

    handlers = _registry.setdefault(name, [])
    already_exclusive = any(handler.exclusive for handler in handlers)
    if handlers and (exclusive or already_exclusive):
        reason = "已声明为排他" if already_exclusive else "排他注册必须来自第一个 handler"
        raise RuntimeError(
            f"hook {name!r} 已有 handler {handlers[0].ext!r}（{reason}），"
            f"拒绝注册 {ext or _current_ext.get()!r}"
        )

    handlers.append(
        HookHandler(
            name=name,
            fn=fn,
            priority=priority,
            ext=ext or _current_ext.get(),
            fn_name=getattr(fn, "__qualname__", getattr(fn, "__name__", repr(fn))),
            log_fields=tuple(log_fields),
            log_result=log_result,
            exclusive=exclusive,
        )
    )
    handlers.sort(key=lambda h: h.priority)


def hooks(
    name: str,
    fn=None,
    *,
    priority: int = 100,
    exclusive: bool = False,
    log_fields: tuple[str, ...] | list[str] = (),
    log_result: bool = False,
):
    """模块级注册：``hooks("llm.turn.complete", fn)`` 或装饰器用法。"""
    if fn is None:
        def _decorator(func):
            register_hook(
                name,
                func,
                priority=priority,
                exclusive=exclusive,
                log_fields=log_fields,
                log_result=log_result,
            )
            return func

        return _decorator
    register_hook(
        name,
        fn,
        priority=priority,
        exclusive=exclusive,
        log_fields=log_fields,
        log_result=log_result,
    )
    return fn


def _trace_value(value: Any, limit: int = 500) -> Any:
    """把要记录的值压成可安全写入日志的短文本。"""
    if value is None:
        return None
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - 无法序列化时退回 repr
        text = repr(value)
    return text if len(text) <= limit else f"{text[:limit]}…"


async def dispatch(name: str, event: Any, *, propagate: tuple[type[BaseException], ...] = ()) -> list[Any]:
    """按顺序 await 所有 handler；返回每个 handler 的结果列表。

    每个扩展点结束时记录一条 ``hook.done``：扩展名、函数名、耗时，以及扩展
    自己声明要记录的字段（``log_fields``）与返回值（``log_result``）。
    ``propagate`` 里的异常不隔离、直接抛出（例如路由要把 SkillNotFound
    映射成 404）。
    """
    global _loop
    _loop = asyncio.get_running_loop()

    handlers = list(_registry.get(name, []))
    results: list[Any] = []
    timings: list[dict[str, Any]] = []
    started = time.perf_counter()

    for handler in handlers:
        handler_started = time.perf_counter()
        detail = {
            field: _trace_value(getattr(event, field, None))
            for field in handler.log_fields
        }
        try:
            result = await handler.fn(event)
            results.append(result)
            if handler.log_result:
                detail["result"] = _trace_value(result)
        except HookRejected as e:
            logger.warning(
                "hook.rejected",
                hook=name,
                ext=handler.ext,
                fn=handler.fn_name,
                code=e.code,
                message=e.message,
                duration_ms=round((time.perf_counter() - handler_started) * 1000, 3),
                **detail,
            )
            raise
        except Exception as e:  # noqa: BLE001 - 单个扩展失败不能拖垮主流程
            if propagate and isinstance(e, propagate):
                raise
            logger.warning(
                "hook.error",
                hook=name,
                ext=handler.ext,
                fn=handler.fn_name,
                error=str(e),
                duration_ms=round((time.perf_counter() - handler_started) * 1000, 3),
                **detail,
            )
        timings.append(
            {
                "ext": handler.ext,
                "fn": handler.fn_name,
                "ms": round((time.perf_counter() - handler_started) * 1000, 3),
                **detail,
            }
        )

    if handlers:
        logger.info(
            "hook.done",
            hook=name,
            handlers=timings,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )
    return results


async def dispatch_first(name: str, event: Any) -> Any | None:
    """按顺序执行，命中即停（首个非 ``None`` 结果）。

    与 ``dispatch`` 相同的隔离规则：``HookRejected`` 立即中断并向上抛，
    其它异常记 ``hook.error`` 后继续。认证链（``auth.authenticate``）与
    会话选择（``llm.session.resolve``）用它，避免“赢家之后仍有 provider
    看到已被认领的凭据”。
    """
    global _loop
    _loop = asyncio.get_running_loop()

    handlers = list(_registry.get(name, []))
    if not handlers:
        return None

    timings: list[dict[str, Any]] = []
    started = time.perf_counter()
    winner: Any = None

    for handler in handlers:
        handler_started = time.perf_counter()
        detail = {
            field: _trace_value(getattr(event, field, None))
            for field in handler.log_fields
        }
        try:
            result = await handler.fn(event)
        except HookRejected as e:
            logger.warning(
                "hook.rejected",
                hook=name,
                ext=handler.ext,
                fn=handler.fn_name,
                code=e.code,
                message=e.message,
                duration_ms=round((time.perf_counter() - handler_started) * 1000, 3),
                **detail,
            )
            raise
        except Exception as e:  # noqa: BLE001 - 单个扩展失败不能拖垮主流程
            logger.warning(
                "hook.error",
                hook=name,
                ext=handler.ext,
                fn=handler.fn_name,
                error=str(e),
                duration_ms=round((time.perf_counter() - handler_started) * 1000, 3),
                **detail,
            )
            timings.append(
                {
                    "ext": handler.ext,
                    "fn": handler.fn_name,
                    "ms": round((time.perf_counter() - handler_started) * 1000, 3),
                    **detail,
                }
            )
            continue

        if handler.log_result:
            detail["result"] = _trace_value(result)
        timings.append(
            {
                "ext": handler.ext,
                "fn": handler.fn_name,
                "ms": round((time.perf_counter() - handler_started) * 1000, 3),
                **detail,
            }
        )
        if result is not None:
            winner = result
            break

    logger.info(
        "hook.done",
        hook=name,
        hit=None if winner is None else timings[-1]["ext"],
        handlers=timings,
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
    )
    return winner


def dispatch_blocking(name: str, event: Any, timeout: float = 30.0) -> list[Any]:
    """engine 同步线程调用异步 hook 的唯一入口。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("在事件循环线程里请用 await dispatch(...)")

    if _loop is None:
        logger.warning("hook-no-loop", hook=name)
        return []

    try:
        future = asyncio.run_coroutine_threadsafe(dispatch(name, event), _loop)
        return future.result(timeout)
    except FutureTimeout:
        logger.warning("hook-timeout", hook=name, timeout=timeout)
        return []
    except Exception as e:  # noqa: BLE001 - 扩展不能把 engine 线程带崩
        logger.warning("hook-blocking-error", hook=name, error=str(e))
        return []


def registered_hooks() -> dict[str, list[str]]:
    """供 /admin/extensions 查看：hook -> 扩展名列表。"""
    return {name: [h.ext for h in handlers] for name, handlers in _registry.items()}


def snapshot_hooks() -> dict[str, list[HookHandler]]:
    return {name: list(handlers) for name, handlers in _registry.items()}


def restore_hooks(snapshot: dict[str, list[HookHandler]]) -> None:
    _registry.clear()
    _registry.update({name: list(handlers) for name, handlers in snapshot.items()})


def reset_hooks() -> None:
    """测试用：清空注册表与宿主 loop。"""
    global _loop
    _registry.clear()
    _loop = None
