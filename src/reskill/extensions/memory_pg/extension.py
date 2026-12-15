"""PostgreSQL memory extension (ported from SkillForge's memory_pg).

It claims the same points reSKILL's engine fires — `memory.open`, `memory.task.gate`, `llm.tools`
— and keeps the storage code from `extensions/memory_pg` unchanged. Configuration defaults to the
host settings (`[memory] enabled/checkpoint_threshold`, `[postgres]`); `[extension.memory_pg]`
(validated by `MemoryPgConfig`) may override them, including a `dsn` string.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import structlog
from pydantic import BaseModel

from reskill.core.ext.tools import ToolSpec, tool_from_function

from .core.chat_blocks import append_chat_block, normalize_block
from .factory import MemoryFactory

log = structlog.get_logger(__name__)


class MemoryPgConfig(BaseModel):
    """Extension overrides; absent fields fall back to the main settings."""

    enabled: bool | None = None
    dsn: str = ""
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    database: str | None = None
    checkpoint_threshold: int | None = None


def _postgres_config(api: Any, config: MemoryPgConfig) -> SimpleNamespace:
    pg = api.settings.postgres
    values = {
        "host": config.host if config.host is not None else pg.host,
        "port": config.port if config.port is not None else pg.port,
        "username": config.username if config.username is not None else pg.username,
        "password": config.password if config.password is not None else pg.password,
        "database": config.database if config.database is not None else pg.database,
    }
    if config.dsn:
        try:
            import psycopg.conninfo

            parsed = psycopg.conninfo.conninfo_to_dict(config.dsn)
            if parsed.get("host"):
                values["host"] = parsed["host"]
            if parsed.get("port"):
                values["port"] = int(parsed["port"])
            if parsed.get("user"):
                values["username"] = parsed["user"]
            if parsed.get("password"):
                values["password"] = parsed["password"]
            if parsed.get("dbname"):
                values["database"] = parsed["dbname"]
        except Exception:  # noqa: BLE001 - leave the component defaults when the DSN is partial
            pass
    return SimpleNamespace(**values)


def register(api) -> None:
    config = api.config(MemoryPgConfig)
    enabled = config.enabled if config.enabled is not None else bool(api.settings.memory.enabled)
    threshold = config.checkpoint_threshold or api.settings.memory.checkpoint_threshold
    pg_config = _postgres_config(api, config)
    memory_config = SimpleNamespace(enabled=enabled, checkpoint_threshold=threshold)
    factory = MemoryFactory(pg_config, api.settings.llm, memory_config)

    @api.hooks.memory.open
    async def open_session(ctx: Any, session_id: str, user_message: str = "") -> Any:
        if not enabled or not session_id:
            return None
        user_id = getattr(ctx, "user_id", None)
        if not user_id:
            return None
        try:
            return factory.session(str(user_id))
        except Exception as exc:  # noqa: BLE001 - memory unavailable must not break a turn
            log.warning("memory-open-error", error=str(exc))
            return None

    @api.hooks.memory.task.gate
    async def task_gate(ctx: Any, skill: str, task_id: int | None = None) -> dict[str, Any] | None:
        if not enabled:
            return None
        user_id = getattr(ctx, "user_id", None)
        session_id = getattr(ctx, "session_id", None)
        if not user_id or not session_id:
            return None
        try:
            manager = factory.task_list(str(user_id), str(session_id))
            if manager is None:
                return None
            if task_id is not None:
                return await asyncio.to_thread(manager.gate_check_by_task, task_id)
            return await asyncio.to_thread(manager.gate_check, skill)
        except Exception as exc:  # noqa: BLE001 - gate failure does not block execution
            log.warning("task-gate-check-error", skill=skill, error=str(exc))
            return None

    @api.hooks.llm.tools
    async def tools(ctx: Any, agent: Any = None, message: str = "") -> list[ToolSpec]:
        context = getattr(agent, "context", None)
        if not enabled or context is None:
            return []
        user_id = getattr(context, "user_id", None)
        session_id = getattr(context, "session_id", None)
        if not user_id or not session_id:
            return []
        try:
            memory = factory.session(str(user_id))
            functions = list(factory.tools(str(user_id), memory))
            functions += list(factory.task_tools(str(user_id), str(session_id)))
        except Exception as exc:  # noqa: BLE001 - memory tools unavailable does not break chat
            log.warning("memory-tools-build-error", error=str(exc))
            return []
        return [tool_from_function(fn) for fn in functions]


def append_block(
    *,
    conninfo: str,
    user_id: str,
    session_id: str,
    turn_id: str | None,
    payload: Any,
) -> bool:
    """Optional bridge for old `/admin/push` style payloads (used by migration/tests)."""
    block = normalize_block(payload)
    if block is None or not user_id or not session_id:
        return False
    return append_chat_block(
        conninfo,
        user_id=user_id,
        session_id=session_id,
        turn_id=turn_id,
        block=block,
    )
