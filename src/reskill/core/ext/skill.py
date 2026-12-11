"""Skill 扩展面契约（ADR-0012）。

核心不再拥有 skill 的发现、读取与执行；这些能力由排他 hook 提供。
`skill.*` 的 handler 直接收位置参数（`ctx` 起头，其余按点名声明），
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
