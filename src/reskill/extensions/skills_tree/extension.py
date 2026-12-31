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

from reskill.extensions.skills_tree.provider import DEFAULT_PRUNE, SkillsTreeProvider
from reskill.skills import (
    ClassicSkillFormat,
    PythonSkillFormat,
    SkillsProvider,
    available_formats,
)
from reskill.skills.access import visible_names
from reskill.skills.personal import (
    personal_prompt_snippet,
    personal_skills,
    personal_specs,
    wrap_tools,
)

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

    @api.hooks.skill.catalog
    async def catalog(ctx) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        if ctx is None:
            # `context=None` is the admin view (`skill.catalog` with no request): the whole
            # catalog, unfiltered — the permission policy must not hide skills from the page
            # that grants them. A request always carries a context and is filtered.
            return specs
        allowed = await visible_names(ctx, specs, hooks=api.app.hooks)
        personal = await personal_skills(ctx, api.app.hooks)
        return [spec for spec in specs if spec.name in allowed] + personal_specs(personal)

    @api.hooks.skill.tree
    async def tree(ctx) -> list:
        return await asyncio.to_thread(provider.tree)

    @api.hooks.skill.select
    async def select(ctx, message) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ctx, specs, hooks=api.app.hooks)
        personal = await personal_skills(ctx, api.app.hooks)
        return [spec for spec in specs if spec.name in allowed] + personal_specs(personal)

    @api.hooks.skill.load
    async def load(ctx, skill, kind, path) -> str:
        personal = await personal_skills(ctx, api.app.hooks)
        loaded = personal.get(str(skill))
        if loaded is not None:
            return loaded.read(kind, path)
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ctx, specs, hooks=api.app.hooks)
        return await asyncio.to_thread(provider.load, skill, kind, path, allowed)

    @api.hooks.skill.execute
    async def execute(ctx, skill, agent, script, args, params, task_id) -> dict[str, Any]:
        personal = await personal_skills(ctx, api.app.hooks)
        if str(skill) in personal:
            return {"error": "personal skills have no scripts", "code": -1}
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ctx, specs, hooks=api.app.hooks)
        if agent is not None:
            gate = await api.app.hooks.dispatch_first(
                "memory.task.gate",
                ctx,
                skill,
                task_id,
            )
            if gate and gate.get("blocked"):
                return {
                    "error": "该 SKILL 有未完成任务项，先补齐再执行",
                    "code": -1,
                    "blocked_by_gate": True,
                    "tasks": gate.get("tasks", []),
                }
        return await provider.execute(
            skill=skill,
            script=script,
            args=args,
            params=params,
            context=ctx,
            allowed=allowed,
        )

    @api.hooks.llm.system_prompt
    async def system_prompt(ctx, agent, message) -> str:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ctx, specs, hooks=api.app.hooks)
        personal = await personal_skills(ctx, api.app.hooks)
        base = provider.system_prompt_snippet(allowed)
        extra = personal_prompt_snippet(personal_specs(personal))
        return "\n".join(part for part in (base, extra) if part)

    @api.hooks.llm.tools
    async def tools(ctx, agent, message) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ctx, specs, hooks=api.app.hooks)
        personal = await personal_skills(ctx, api.app.hooks)
        found = provider.tool_specs(agent, allowed)
        if not found and personal:
            found = SkillsProvider([]).tool_specs(agent, allowed)
        return wrap_tools(found, personal)

    @api.hooks.file.changed
    async def file_changed(changes) -> None:
        await asyncio.to_thread(provider.reload_changes, changes)
