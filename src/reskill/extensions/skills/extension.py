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

from reskill.core.ext.memory import TaskGateEvent
from reskill.skills import (
    ClassicSkillFormat,
    PythonSkillFormat,
    SkillsProvider,
    available_formats,
)
from reskill.skills.access import visible_names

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
        return provider.system_prompt_snippet([spec for spec in specs if spec.name in allowed])

    @api.hook("llm.tools")
    async def tools(ev) -> list:
        specs = await asyncio.to_thread(provider.catalog)
        allowed = await visible_names(ev.context, specs, hooks=api.app.hooks)
        return provider.tool_specs(ev.agent, allowed)
