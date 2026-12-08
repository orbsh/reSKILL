"""LLM 工具与 system prompt 扩展面。

核心不再内置任何工具 schema，也不拼装 skill 提示词：两者都由扩展注册：
- ``llm.tools``：返回 ``list[ToolSpec]``，核心合并成 openai tools；
- ``llm.system_prompt``：返回提示词片段，核心按顺序拼接。

handler 统一收一个参数 dict，返回 str 或 (str, is_error)；核心不解释参数含义。
"""
from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolSpec:
    """一个 LLM 工具的 schema + 执行函数。"""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
    handler: Callable[[dict[str, Any]], Any] | None = None
    # True 表示这次调用消耗一轮工具配额（当前仅 skill 脚本）；
    # 计数留在引擎，但“哪些工具计轮次”由扩展声明，核心不认识工具名。
    uses_quota: bool = False

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters
                or {"type": "object", "properties": {}, "required": []},
            },
        }


@dataclass(slots=True)
class ToolsEvent:
    """核心向扩展征集本轮工具定义。"""

    context: Any | None
    agent: Any | None = None
    message: str = ""


@dataclass(slots=True)
class SystemPromptEvent:
    """核心向扩展征集 system prompt 片段（按注册顺序拼接）。"""

    context: Any | None
    agent: Any | None = None
    message: str = ""


def function_schema(fn: Callable[..., Any]) -> dict[str, Any]:
    """把普通 Python 函数 + docstring 转成 openai function schema。

    极简解析：docstring 首段做 description，参数类型按注解推断。
    """
    name = getattr(fn, "__name__", "") or "tool"
    doc = inspect.getdoc(fn) or ""
    first_line = doc.strip().split("\n")[0].strip() if doc else ""
    description = first_line or name

    signature = inspect.signature(fn)
    properties: dict[str, Any] = {}
    required: list[str] = []

    arg_hints: dict[str, str] = {}
    if doc:
        for line in doc.split("\n"):
            stripped = line.strip()
            if stripped.startswith(("Args:", "参数:")):
                continue
            if stripped and ":" in stripped and not stripped.startswith(("Returns:", "返回:", ">>>")):
                key, _, _ = stripped.partition(":")
                if key.strip().isidentifier():
                    arg_hints[key.strip()] = stripped

    for pname, param in signature.parameters.items():
        if pname in ("self", "cls", "args", "kwargs"):
            continue
        ptype: dict[str, Any] = {"type": "string"}
        ann = param.annotation
        if ann is not inspect.Parameter.empty:
            name_l = getattr(ann, "__name__", str(ann)).lower()
            if "int" in name_l:
                ptype = {"type": "integer"}
            elif "float" in name_l:
                ptype = {"type": "number"}
            elif "bool" in name_l:
                ptype = {"type": "boolean"}
            elif "list" in name_l or "dict" == name_l:
                ptype = {"type": "array"} if "list" in name_l else {"type": "object"}

        hint = arg_hints.get(pname)
        if hint and ":" in hint:
            _, _, desc = hint.partition(":")
            hint = desc.strip()
        prop = dict(ptype)
        if hint:
            prop["description"] = hint
        properties[pname] = prop
        if param.default is inspect.Parameter.empty:
            required.append(pname)

    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def tool_from_function(
    fn: Callable[..., Any],
    *,
    uses_quota: bool = False,
) -> ToolSpec:
    """把 ``fn(**kwargs)`` 形式的函数包装成 ToolSpec。"""

    schema = function_schema(fn)
    function = schema["function"]

    def handler(args: dict[str, Any]) -> Any:
        return fn(**args)

    return ToolSpec(
        name=function["name"],
        description=function["description"],
        parameters=function["parameters"],
        handler=handler,
        uses_quota=uses_quota,
    )
