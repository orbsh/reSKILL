"""传给扩展 ``register(api)`` 的 API 对象。"""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import structlog
from pydantic import BaseModel

from .bus import register_event
from .hooks import register_hook

logger = structlog.get_logger(__name__)

T = TypeVar("T", bound=BaseModel)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


@dataclass(slots=True)
class ExtensionAPI:
    name: str
    namespace: str
    directory: Path
    settings: Any
    raw_config: dict[str, Any] = field(default_factory=dict)
    _tasks: set[asyncio.Task] = field(default_factory=set)

    def hook(
        self,
        name: str,
        fn: Callable[[Any], Awaitable[Any]] | None = None,
        *,
        priority: int = 100,
        exclusive: bool = False,
        log_fields: tuple[str, ...] | list[str] = (),
        log_result: bool = False,
    ):
        """注册 hook；``exclusive`` 为 True 时同一 hook 只允许一个 handler。

        排他性由第一次注册声明；之后任何注册（排他或普通）都会失败。
        ``log_fields`` / ``log_result`` 声明核心日志里额外要记录的字段与返回值。
        """
        if fn is None:
            def _decorator(func):
                register_hook(
                    name,
                    func,
                    priority=priority,
                    ext=self.name,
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
            ext=self.name,
            exclusive=exclusive,
            log_fields=log_fields,
            log_result=log_result,
        )
        return fn

    def on(
        self,
        action: str,
        fn: Callable[[Any], Awaitable[Any]] | None = None,
        *,
        log_payload: bool = False,
        log_result: bool = False,
    ):
        """注册 ``<namespace>:request:<action>``；可作装饰器。"""
        if fn is None:
            def _decorator(func):
                register_event(
                    self.namespace,
                    action,
                    func,
                    ext=self.name,
                    log_payload=log_payload,
                    log_result=log_result,
                )
                return func

            return _decorator
        register_event(
            self.namespace,
            action,
            fn,
            ext=self.name,
            log_payload=log_payload,
            log_result=log_result,
        )
        return fn

    def config(self, model: type[T]) -> T:
        """Read extension config, overridden by the main config.

        Precedence: the manifest's ``[setting]`` and the extension's own config file first, then
        ``[extension.<name>]``, then the legacy ``[extensions.config.<name>]``.
        """
        section = (getattr(self.settings, "extension", {}) or {}).get(self.name, {}) or {}
        legacy = self.settings.extensions.config.get(self.name, {}) or {}
        merged = _deep_merge(self.raw_config, section)
        merged = _deep_merge(merged, legacy)
        return model.model_validate(merged)

    def spawn(self, coro: Awaitable[Any], name: str = "") -> asyncio.Task:
        """fire-and-forget，异常记日志，不把错误抛回事件循环。"""
        if not inspect.isawaitable(coro):
            raise TypeError("api.spawn 需要 awaitable")

        task = asyncio.create_task(coro, name=name or f"ext-{self.name}")
        self._tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.warning(
                    "ext-spawn-error",
                    ext=self.name,
                    task=t.get_name(),
                    error=str(exc),
                )

        task.add_done_callback(_done)
        return task
