"""认证扩展契约（ADR-0013）。

核心只收集凭据并调用 ``auth.authenticate``；身份来源、校验方式与变量注入
都归扩展。链式语义：

- provider 不认识的凭据返回 ``None``，让链继续；
- provider 认领凭据后必须给出结果或抛异常，不降级为匿名；
- 全部 ``None`` = 匿名。

``AuthRejected`` / ``AuthError`` 继承 ``HookRejected``：dispatch 对
``HookRejected`` 立即中断并向上抛，适配器据此映射 401 / 503。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from reflux.hooks import HookRejected


@dataclass(slots=True)
class AuthRequest:
    """一次请求的原始凭据；由核心适配器从 HTTP / WS 收集。"""

    transport: str  # http / ws
    headers: dict[str, str]
    cookies: dict[str, str]
    query: dict[str, str]


@dataclass(slots=True)
class AuthResult:
    """认证成功结果；``metadata`` 原样并入 ``AgentContext.metadata``。"""

    user_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class AuthRejected(HookRejected):  # noqa: N818 - 对外契约名
    """凭据存在但无效：HTTP 401，WS 错误帧后关闭。"""

    def __init__(self, message: str = "认证失败", code: int = 401):
        super().__init__(code=code, message=message)


class AuthError(HookRejected):  # noqa: N818 - 对外契约名
    """验证后端不可用：HTTP 503，WS 错误帧后关闭。"""

    def __init__(self, message: str = "认证后端不可用", code: int = 503):
        super().__init__(code=code, message=message)
