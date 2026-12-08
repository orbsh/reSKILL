"""扩展加载器（ADR-0011 / 0014）。

只加载 ``[extensions] enabled`` 白名单里的扩展，顺序即加载顺序。
没有内置/外部之分：仓库自带的扩展与第三方扩展走同一条路径。
加载失败默认隔离（记 ERROR 后跳过），``strict=true`` 时直接中止启动。
"""
from __future__ import annotations

import importlib.util
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from ..config import settings
from ..settings import load_config_file, resolve_config_path
from .api import ExtensionAPI
from .bus import reset_events, restore_events, snapshot_events
from .hooks import (
    reset_current_extension,
    reset_hooks,
    restore_hooks,
    set_current_extension,
    snapshot_hooks,
)
from .manifest import ExtensionManifest

logger = structlog.get_logger(__name__)


@dataclass(slots=True)
class ExtensionInfo:
    name: str
    namespace: str | None = None
    path: str | None = None
    status: str = "loaded"       # loaded / skipped / failed
    error: str = ""
    load_ms: float | None = None


_loaded = False
_infos: list[ExtensionInfo] = []
_namespaces: dict[str, str] = {}


def _load_config(directory: Path) -> dict[str, Any]:
    path = resolve_config_path(directory / "config")
    if path is None:
        return {}
    try:
        return load_config_file(path)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"读取扩展配置失败 {path}: {e}") from e


def _merge_config(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge a manifest's `[setting]` defaults with the extension's config file."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_config(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_one(directory: Path) -> ExtensionInfo:
    started = time.perf_counter()
    manifest = ExtensionManifest.from_dir(directory)

    if manifest.namespace in _namespaces:
        raise ValueError(
            f"namespace {manifest.namespace!r} 已被扩展 "
            f"{_namespaces[manifest.namespace]!r} 占用"
        )

    raw_config = _merge_config(manifest.setting, _load_config(directory))
    api = ExtensionAPI(
        name=manifest.name,
        namespace=manifest.namespace,
        directory=directory,
        settings=settings,
        raw_config=raw_config,
    )

    entry = directory / manifest.entry
    module_name = f"reskill_ext_core_{manifest.name}"
    # 按“包”加载：扩展内部可以用 ``from .provider import ...``，不同扩展
    # 各自的 provider.py 不会在 sys.modules 的裸名字空间里互相覆盖。
    spec = importlib.util.spec_from_file_location(
        module_name, entry, submodule_search_locations=[str(directory)]
    )
    if spec is None or spec.loader is None:
        raise ValueError(f"无法加载扩展入口: {entry}")

    old_hooks = snapshot_hooks()
    old_events = snapshot_events()
    token = set_current_extension(manifest.name)
    inserted = str(directory) not in sys.path
    if inserted:
        sys.path.insert(0, str(directory))
    try:
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        register = getattr(module, "register", None)
        if not callable(register):
            raise ValueError(f"扩展 {manifest.name!r} 缺少 register(api)")
        register(api)
    except Exception:
        restore_hooks(old_hooks)
        restore_events(old_events)
        sys.modules.pop(module_name, None)
        raise
    finally:
        if inserted:
            try:
                sys.path.remove(str(directory))
            except ValueError:
                pass
        reset_current_extension(token)

    _namespaces[manifest.namespace] = manifest.name
    load_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "extension-loaded",
        name=manifest.name,
        namespace=manifest.namespace,
        path=str(directory),
        load_ms=load_ms,
    )
    return ExtensionInfo(
        name=manifest.name,
        namespace=manifest.namespace,
        path=str(directory),
        load_ms=load_ms,
    )


def load_extensions(*, strict: bool | None = None) -> list[ExtensionInfo]:
    """加载扩展；重复调用是幂等的。"""
    global _loaded

    if _loaded:
        return list(_infos)

    started = time.perf_counter()
    strict_mode = settings.extensions.strict if strict is None else strict
    disabled = set(settings.extensions.disabled)
    enabled = list(settings.extensions.enabled)

    # 兼容旧 loader 的入口；reSKILL 的 host loader 负责项目根 + built-in 合并。
    root = Path(settings.extensions.paths[0] if settings.extensions.paths else settings.extensions.path)
    loaded_names = {info.name for info in _infos if info.status == "loaded"}
    seen: set[str] = set()
    for name in enabled:
        if name in seen:
            continue
        seen.add(name)
        if name in disabled:
            _infos.append(ExtensionInfo(name=name, status="skipped", error="disabled"))
            continue
        if name in loaded_names:
            continue
        directory = root / name
        try:
            info = _load_one(directory)
            _infos.append(info)
            loaded_names.add(info.name)
        except Exception as e:  # noqa: BLE001
            logger.error(
                "extension-load-failed",
                name=name,
                path=str(directory),
                error=str(e),
            )
            _infos.append(
                ExtensionInfo(
                    name=name,
                    path=str(directory),
                    status="failed",
                    error=str(e),
                )
            )
            if strict_mode:
                raise

    _loaded = True
    logger.info(
        "extensions-loaded",
        loaded=sum(1 for i in _infos if i.status == "loaded"),
        failed=sum(1 for i in _infos if i.status == "failed"),
        skipped=sum(1 for i in _infos if i.status == "skipped"),
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
    )
    return list(_infos)


def extension_infos() -> list[dict[str, Any]]:
    return [
        {
            "name": item.name,
            "namespace": item.namespace,
            "path": item.path,
            "status": item.status,
            "error": item.error,
            "load_ms": item.load_ms,
        }
        for item in _infos
    ]


def reset_extensions() -> None:
    """测试用：清空扩展注册状态。"""
    global _loaded
    _loaded = False
    _infos.clear()
    _namespaces.clear()
    reset_hooks()
    reset_events()
