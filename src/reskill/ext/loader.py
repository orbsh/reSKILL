"""Load reSKILL host extensions.

The copied loader creates its own `ExtensionAPI` before the host has an app; reSKILL needs the same
load discipline (manifest, package import, hook rollback, enabled whitelist) but a different API
object that can collect pages, islands, uplinks and the login seam. This module keeps that host half
in reSKILL so the copied core stays untouched.
"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path
from typing import Any

import structlog

from reskill.core.config import settings
from reskill.core.ext.bus import reset_events, restore_events, snapshot_events
from reskill.core.ext.hooks import (
    reset_current_extension,
    reset_hooks,
    restore_hooks,
    set_current_extension,
    snapshot_hooks,
)
from reskill.core.ext.loader import ExtensionInfo
from reskill.core.ext.manifest import ExtensionManifest
from reskill.core.settings import load_config_file, resolve_config_path
from reskill.skills.registry import reset_skill_formats

from .api import ReskillAPI
from .contributions import HOST, reset_host

__all__ = ["extension_infos", "load_extensions", "reset_extensions"]

log = structlog.get_logger(__name__)

_BUILTIN_ROOT = Path(__file__).resolve().parents[1] / "extensions"
_loaded = False
_infos: list[ExtensionInfo] = []
_namespaces: dict[str, str] = {}


def _load_config(directory: Path) -> dict[str, Any]:
    path = resolve_config_path(directory / "config")
    if path is None:
        return {}
    try:
        return load_config_file(path)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"读取扩展配置失败 {path}: {exc}") from exc


def _merge_config(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge a manifest's `[setting]` defaults with the extension's config file."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_config(merged[key], value)
        else:
            merged[key] = value
    return merged


def _extension_roots() -> tuple[Path, ...]:
    """Project roots first, packaged built-ins last; first same-name root wins."""
    configured = [Path(path) for path in settings.extensions.paths]
    if not configured:
        configured = [Path(settings.extensions.path)]
    elif configured == [Path("extensions")] and settings.extensions.path != "extensions":
        configured = [Path(settings.extensions.path)]
    roots = list(configured)
    if _BUILTIN_ROOT not in roots:
        roots.append(_BUILTIN_ROOT)
    return tuple(roots)


def _find_extension(name: str, roots: tuple[Path, ...] | None = None) -> Path | None:
    """Resolve one extension name; duplicate names in project roots are ambiguities."""
    candidates = [
        root / name
        for root in (roots or _extension_roots())
        if (root / name / "ext.toml").is_file()
    ]
    builtin = _BUILTIN_ROOT / name
    project_candidates = [path for path in candidates if path != builtin]
    if len(project_candidates) > 1:
        paths = ", ".join(str(path) for path in project_candidates)
        raise ValueError(f"extension {name!r} exists in more than one project root: {paths}")
    if project_candidates:
        return project_candidates[0]
    return builtin if builtin.is_dir() else None


def _load_one(directory: Path) -> ExtensionInfo:
    started = time.perf_counter()
    manifest = ExtensionManifest.from_dir(directory)
    if manifest.namespace in _namespaces:
        raise ValueError(
            f"namespace {manifest.namespace!r} 已被扩展 "
            f"{_namespaces[manifest.namespace]!r} 占用"
        )

    api = ReskillAPI(
        name=manifest.name,
        namespace=manifest.namespace,
        directory=directory,
        settings=settings,
        raw_config=_merge_config(manifest.setting, _load_config(directory)),
        contributions=HOST,
    )

    entry = directory / manifest.entry
    module_name = f"reskill_ext_{manifest.name}"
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
    log.info(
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
    """Load the enabled extensions once and collect their host contributions."""
    global _loaded

    if _loaded:
        return list(_infos)

    started = time.perf_counter()
    strict_mode = settings.extensions.strict if strict is None else strict
    disabled = set(settings.extensions.disabled)
    enabled = list(settings.extensions.enabled)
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
        directory: Path | None = None
        try:
            directory = _find_extension(name)
            if directory is None:
                raise ValueError(f"extension {name!r} not found in project roots or built-ins")
            info = _load_one(directory)
            _infos.append(info)
            loaded_names.add(info.name)
        except Exception as exc:  # noqa: BLE001
            log.error(
                "extension-load-failed",
                name=name,
                path=str(directory) if directory is not None else "",
                error=str(exc),
            )
            _infos.append(
                ExtensionInfo(
                    name=name,
                    path=str(directory) if directory is not None else "",
                    status="failed",
                    error=str(exc),
                )
            )
            if strict_mode:
                raise

    _loaded = True
    log.info(
        "extensions-loaded",
        loaded=sum(1 for item in _infos if item.status == "loaded"),
        failed=sum(1 for item in _infos if item.status == "failed"),
        skipped=sum(1 for item in _infos if item.status == "skipped"),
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
    """Test hook: clear loader state, hooks, events and the collected contributions."""
    global _loaded
    _loaded = False
    _infos.clear()
    _namespaces.clear()
    reset_host()
    reset_hooks()
    reset_events()
    reset_skill_formats()
