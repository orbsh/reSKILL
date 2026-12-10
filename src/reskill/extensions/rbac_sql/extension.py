"""The SQL role source for `skill_rbac`.

This extension owns storage and nothing else: it registers the exclusive `rbac.source` hook and
returns a store. All policy (roles, inheritance, deny precedence) lives in `reskill/skills/rbac.py`,
so a second backend replaces this module without touching the filter.
"""

from __future__ import annotations

from pathlib import Path

import structlog
from pydantic import BaseModel

from .store import RbacSqliteStore

log = structlog.get_logger(__name__)


class RbacSqlConfig(BaseModel):
    """Extension config; `ext.toml` defaults are overridden by `[extension.rbac_sql]`."""

    path: str = ".reskill/rbac.sqlite3"


def register(api) -> None:
    config = api.config(RbacSqlConfig)
    store = RbacSqliteStore(Path(config.path))
    store.ensure_schema()

    @api.hook("rbac.source", exclusive=True)
    async def source(ev):
        return store

    log.info("rbac-sql-ready", path=str(store.path))
