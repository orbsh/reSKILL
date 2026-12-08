"""
引擎模块（ADR-0006：自研 tool-call 循环）

单一引擎。不再有 agno / hermes 双引擎分发——用 openai SDK 直连
self-written while 工具循环（engine/llm.py）。

skill 与工具不再由引擎内置：它们经 ``skill.*`` / ``llm.tools`` /
``llm.system_prompt`` hooks 由扩展提供。
"""

from .llm import create_agent

__all__ = [
    "create_agent",
]
