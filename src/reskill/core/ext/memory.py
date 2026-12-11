"""记忆扩展契约（ADR-0015）。

核心不持有存储，也不认识 `session_messages` / `tasks`：

- ``memory.open``：每轮开始由核心调用 `handler(ctx, session_id, user_message)`，返回一个会话句柄
  （用 ``uniq`` 声明，单实现）。句柄由扩展实现，核心只使用三个方法：
  ``push_user_message`` / ``get_context`` / ``write_assistant_message``。
- ``memory.task.gate``：skill 执行前的任务门禁 `handler(ctx, skill, task_id)`（首个非 None 胜出）。

没有记忆扩展时，`memory.open` 返回 ``None``：对话照常进行，只是没有上下文注入
与落库。

`MemorySessionEvent` / `BlockAppendEvent` 是会话切换与结构化块暂存的载荷；它们各自
对应的点当前不在 `reskill.hooks` 里，故仍以对象（而非位置参数）传递。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(slots=True)
class MemorySessionEvent:
    context: Any | None
    session_id: str | None = None
    old_session_id: str | None = None
    reason: str = ""


@dataclass(slots=True)
class BlockAppendEvent:
    context: Any | None
    user_id: str | None
    session_id: str | None
    turn_id: str | None
    payload: Any


class MemoryHandle(Protocol):
    """``memory.open`` 返回值的最小契约（duck typing，扩展无需继承）。"""

    def push_user_message(self, session_id: str, content: str) -> None: ...

    def get_context(self, session_id: str) -> list[dict]: ...

    def write_assistant_message(
        self, session_id: str, content: str, *, turn_id: str | None = None
    ) -> None: ...

    def drop_pending(self, session_id: str) -> None: ...
