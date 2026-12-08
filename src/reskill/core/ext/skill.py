"""Skill 扩展面契约（ADR-0012）。

核心不再拥有 skill 的发现、读取与执行；这些能力由 provider 型 hook 提供。
SkillSpec 是核心与 provider 之间唯一的交换结构（只带元数据，不带正文）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class SkillNotFound(Exception):  # noqa: N818 - 对外契约名
    """skill / reference / script 不在 provider 清单里。"""

    def __init__(self, name: str, kind: str = "skill"):
        super().__init__(f"skill not found: {kind}={name}")
        self.name = name
        self.kind = kind


@dataclass(slots=True)
class SkillSpec:
    """skill 元数据（不含 instructions 正文）。"""

    name: str
    description: str = ""
    scripts: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    interface: dict[str, Any] = field(default_factory=dict)
    source: str = "fs"
    format: str = "classic"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SkillCatalogEvent:
    """请求全部可用 skill 的元数据。"""

    context: Any | None

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None


@dataclass(slots=True)
class SkillSelectEvent:
    """本轮要注入的 skill 子集；provider 决定筛选与顺序。"""

    context: Any | None
    message: str = ""


@dataclass(slots=True)
class SkillLoadEvent:
    """按需读取 skill 正文 / reference / script 源码。

    kind ∈ instructions / reference / source；path 为清单内的精确文件名。
    """

    context: Any | None
    skill: str
    kind: str
    path: str | None = None


@dataclass(slots=True)
class SkillExecuteEvent:
    """执行 skill 脚本。

    ``agent`` 仅由引擎工具路径传入：有 agent 表示来自 LLM 工具调用（受任务
    gate 与回调轮约束），``None`` 表示 HTTP / WS 直调（按既有语义绕过 gate）。
    """

    context: Any | None
    skill: str
    agent: Any | None = None
    script: str | None = None
    args: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    task_id: int | None = None

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None
