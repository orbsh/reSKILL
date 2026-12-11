"""Tree-shaped skill provider: hierarchical prompt, BM25 discovery, dynamic loading.

The flat `skills` extension owns sibling directories only. This provider uses the same skill format
plugins but treats the directory hierarchy as the catalog: branch descriptions enter the system
prompt, leaf names stay small, and leaf descriptions are indexed with SQLite FTS5/BM25.

Do not enable `skills` and `skills_tree` together. They both register the skill provider hooks and
would inject two catalogs into the same turn.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from pydantic import BaseModel, Field

from reskill.core.ext.memory import TaskGateEvent
from reskill.extensions.skills_tree.provider import DEFAULT_PRUNE, SkillsTreeProvider
from reskill.skills import (
    ClassicSkillFormat,
    PythonSkillFormat,
    available_formats,
)
from reskill.skills.access import visible_names

logger = structlog.get_logger(__name__)


class SkillsTreeConfig(BaseModel):
    """Extension config; `ext.toml` defaults are overridden by `[extension.skills_tree]`."""

    paths: list[str] = Field(default_factory=list)
    index_path: str = ".reskill/skills_tree.sqlite3"
    branch_description_limit: int = 240
    result_description_limit: int = 500
    top_k: int = 8
    max_depth: int | None = None
    prune: list[str] = Field(default_factory=lambda: list(DEFAULT_PRUNE))
    build_on_start: bool = True


def register(api) -> None:
    if "skills" in set(api.settings.extensions.enabled):
        raise ValueError("skills_tree and skills cannot be enabled together")

    names = {fmt.name for fmt in available_formats()}
    if "python" not in names:
        api.skill_format(PythonSkillFormat())
    if "classic" not in names:
        api.skill_format(ClassicSkillFormat())

    config = api.config(SkillsTreeConfig)
    roots = config.paths or list(api.settings.skills.path)
    provider = SkillsTreeProvider(
        roots,
        index_path=config.index_path,
        branch_description_limit=config.branch_description_limit,
        result_description_limit=config.result_description_limit,
        top_k=config.top_k,
        prune=config.prune,
        max_depth=config.max_depth,
        api=api,
    )
    if config.build_on_start:
        try:
            provider.build()
        except Exception as exc:  # noqa: BLE001 - a broken catalog must not stop the host
            logger.exception("skills-tree-build-failed", error=str(exc))

    @api.hook("skill.catalog", exclusive=True)
    async def catalog(ev) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ev.context, specs, hooks=api.app.hooks)
        return [spec for spec in specs if spec.name in allowed]

    @api.hook("skill.select", exclusive=True)
    async def select(ev) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ev.context, specs, hooks=api.app.hooks)
        return [spec for spec in specs if spec.name in allowed]

    @api.hook("skill.load", exclusive=True)
    async def load(ev) -> str:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ev.context, specs, hooks=api.app.hooks)
        return await asyncio.to_thread(provider.load, ev.skill, ev.kind, ev.path, allowed)

    @api.hook("skill.execute", exclusive=True)
    async def execute(ev) -> dict[str, Any]:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ev.context, specs, hooks=api.app.hooks)
        if ev.agent is not None:
            gate = await api.app.hooks.dispatch_first(
                "memory.task.gate",
                TaskGateEvent(context=ev.context, skill=ev.skill, task_id=ev.task_id),
            )
            if gate and gate.get("blocked"):
                return {
                    "error": "该 SKILL 有未完成任务项，先补齐再执行",
                    "code": -1,
                    "blocked_by_gate": True,
                    "tasks": gate.get("tasks", []),
                }
        return await provider.execute(
            skill=ev.skill,
            script=ev.script,
            args=ev.args,
            params=ev.params,
            context=ev.context,
            allowed=allowed,
        )

    @api.hook("llm.system_prompt")
    async def system_prompt(ev) -> str:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ev.context, specs, hooks=api.app.hooks)
        return provider.system_prompt_snippet(allowed)

    @api.hook("llm.tools")
    async def tools(ev) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ev.context, specs, hooks=api.app.hooks)
        return provider.tool_specs(ev.agent, allowed)
