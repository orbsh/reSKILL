"""Skills as a host extension: discovery, format detection, loading and execution.

The provider is deliberately split into two plugin seams:

- a format's `detect(directory)` declares which directory layout it owns;
- its `load(directory)` turns that directory into a loaded skill.

`skill.py` (Python class) and `skill.md`/`SKILL.md` (language-neutral) are built-in formats. More
formats can be registered with `api.skill_format(...)` from another extension.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from pydantic import BaseModel, Field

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


class SkillsExtensionConfig(BaseModel):
    """Extension-local overrides; `[skills] path` in the main config is the default."""

    paths: list[str] = Field(default_factory=list)
    build_on_start: bool = True


def register(api) -> None:
    # The two built-in extension points. `api.skill_format` puts them in the shared registry so
    # another extension can add a format without editing this file.
    names = {fmt.name for fmt in available_formats()}
    if "python" not in names:
        api.skill_format(PythonSkillFormat())
    if "classic" not in names:
        api.skill_format(ClassicSkillFormat())

    config = api.config(SkillsExtensionConfig)
    roots = config.paths or list(api.settings.skills.path)
    provider = SkillsProvider(roots, api=api)
    if config.build_on_start:
        try:
            provider.build()
        except Exception as exc:  # noqa: BLE001 - a bad skill must not stop the host
            logger.exception("skills-build-failed", error=str(exc))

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
        base = provider.system_prompt_snippet([spec for spec in specs if spec.name in allowed])
        extra = personal_prompt_snippet(personal_specs(personal))
        return "\n".join(part for part in (base, extra) if part)

    @api.hooks.llm.tools
    async def tools(ctx, agent, message) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ctx, specs, hooks=api.app.hooks)
        personal = await personal_skills(ctx, api.app.hooks)
        return wrap_tools(provider.tool_specs(agent, allowed), personal)

    @api.hooks.file.changed
    async def file_changed(changes) -> None:
        await asyncio.to_thread(provider.reload_changes, changes)
