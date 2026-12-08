"""扩展 manifest 解析与校验（ADR-0011）。

`ext.toml` 只描述身份、加载方式和默认配置，不包含业务逻辑：

    name = "history"
    namespace = "history"
    api = 1
    entry = "extension.py"

    [setting]
    limit = 20

`[setting]` 是扩展自己的默认配置；主配置用 `[extension.<name>]` 覆盖（旧写法
`[extensions.config.<name>]` 仍兼容）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib
from pathlib import Path

_RESERVED_NAMESPACES = {"sys", "llm", "session", "chat", "call", "push"}
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ENTRY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_./-]*\.py$")


@dataclass(frozen=True, slots=True)
class ExtensionManifest:
    name: str
    namespace: str
    api: int
    entry: str
    directory: Path
    setting: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dir(cls, directory: Path) -> ExtensionManifest:
        manifest_path = directory / "ext.toml"
        if not manifest_path.is_file():
            raise ValueError(f"缺少 ext.toml: {manifest_path}")

        with manifest_path.open("rb") as f:
            data = tomllib.load(f)

        name = str(data.get("name") or "").strip()
        namespace = str(data.get("namespace") or name).strip()
        api = int(data.get("api", 0))
        entry = str(data.get("entry") or "extension.py").strip()
        setting = data.get("setting") or {}
        if not isinstance(setting, dict):
            raise ValueError("ext.toml [setting] 必须是 table")

        if name != directory.name:
            raise ValueError(
                f"manifest name={name!r} 与目录名 {directory.name!r} 不一致"
            )
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"非法扩展名: {name!r}（只允许小写字母/数字/下划线）")
        if not _NAME_RE.fullmatch(namespace):
            raise ValueError(f"非法 namespace: {namespace!r}")
        if namespace in _RESERVED_NAMESPACES:
            raise ValueError(f"namespace {namespace!r} 是保留名")
        if api != 1:
            raise ValueError(f"不支持的扩展 API 版本: {api}（当前为 1）")
        if not _ENTRY_RE.fullmatch(entry) or ".." in Path(entry).parts:
            raise ValueError(f"非法 entry: {entry!r}")
        if not (directory / entry).is_file():
            raise ValueError(f"entry 不存在: {directory / entry}")

        return cls(
            name=name,
            namespace=namespace,
            api=api,
            entry=entry,
            directory=directory,
            setting=setting,
        )
