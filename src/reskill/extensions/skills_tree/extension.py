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
from reflux import Context
from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.extensions.skills_tree.provider import DEFAULT_PRUNE, SkillsTreeProvider
from reskill.skills import (
    ClassicSkillFormat,
    PythonSkillFormat,
    SkillsProvider,
    available_formats,
)
from reskill.skills.access import visible_names, visible_names_blocking
from reskill.skills.personal import (
    personal_prompt_snippet,
    personal_skills,
    personal_skills_blocking,
    personal_specs,
    wrap_tools,
)

logger = structlog.get_logger(__name__)

BODY_LIMIT = 20000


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

    # ── the read-only pages: the catalog as a tree, one skill's body behind a click ──────────
    def visible(ctx: Context) -> list:
        """The catalog this request may see. Page handlers run off the loop, so the filter is the
        blocking bridge — a broken permission backend raises instead of opening the catalog."""
        specs = provider.catalog()
        allowed = visible_names_blocking(ctx, specs, hooks=api.app.hooks)
        personal = personal_skills_blocking(ctx, api.app.hooks)
        return [spec for spec in specs if spec.name in allowed] + personal_specs(personal)

    def nav(scope: Any, props: dict[str, Any]) -> Accrete:
        return h.link("技能", href="/skills", id="nav-skills", classes="is-hover-wash")

    def rows(ctx: Context, specs: list) -> list[Accrete]:
        """Indented rows: a segment with no skill of its own is a muted branch, not a link."""
        names = sorted({spec.name.strip("/") for spec in specs})
        own = set(names)
        seen: set[str] = set()
        out: list[Accrete] = []
        for name in names:
            parts = name.split("/")
            for depth in range(1, len(parts)):
                prefix = "/".join(parts[:depth])
                if prefix in seen or prefix in own:
                    continue
                seen.add(prefix)
                out.append(
                    h.text(
                        "\u3000" * (depth - 1) + parts[depth - 1],
                        variant="muted",
                        id=f"skill-branch-{prefix.replace('/', '-')}",
                    )
                )
            if name in seen:
                continue
            seen.add(name)
            out.append(
                h.loom(
                    h.text("\u3000" * (len(parts) - 1), variant="muted"),
                    h.button(parts[-1]),
                    sink=lambda _value, target=name, c=ctx: c.go(f"/skills/{target}"),
                    submit=["button"],
                    id=f"skill-{name.replace('/', '-')}",
                )
            )
        return out

    def index(ctx: Context, match: Any) -> Accrete:
        specs = visible(ctx)
        body = rows(ctx, specs) if specs else [h.text("还没有可见的技能", variant="muted")]
        return h.frame(
            h.text("技能", variant="heading-1"),
            h.text(f"{len(specs)} 个可见技能，点名字看正文（只读）", variant="muted"),
            *body,
            id="skills-page",
            grid={"gap": "4px"},
        )

    def detail(ctx: Context, match: Any) -> Accrete:
        name = str(match.params.get("name") or "").strip("/")
        specs = visible(ctx)
        spec = next((item for item in specs if item.name == name), None)
        back = h.loom(
            h.button("返回"),
            sink=lambda _value: ctx.go("/skills"),
            submit=["button"],
            id="skill-back",
        )
        if spec is None:
            return h.frame(
                h.text("没有这个技能", variant="heading-1"),
                h.text(name or "（空名字）", variant="muted"),
                back,
                id="skill-page",
                grid={"gap": "8px"},
            )
        try:
            personal = personal_skills_blocking(ctx, api.app.hooks)
            if name in personal:
                text = personal[name].read("instructions")
            else:
                text = provider.load(name, "instructions")
        except Exception as exc:  # noqa: BLE001 - a broken skill file is an answer on the page, not a crash
            text = f"读不出正文：{exc}"
        if len(text) > BODY_LIMIT:
            text = text[:BODY_LIMIT] + f"\n\n…（截断：共 {len(text)} 字，这里显示前 {BODY_LIMIT} 字）"
        return h.frame(
            h.text(spec.name, variant="heading-1"),
            h.text(spec.description or "（没有描述）", variant="muted"),
            h.text(
                f"格式 {spec.format} · reference {len(spec.references)} · 脚本 {len(spec.scripts)}",
                variant="muted",
            ),
            h.frame(
                h.text(text),
                id="skill-body",
                variant="skill-body",
            ),
            back,
            id="skill-page",
            grid={"gap": "8px"},
        )

    api.region("nav", key="skills")(nav)
    api.page("/skills", title="技能", auth=True)(index)
    api.page("/skills/{name:path}", title="技能", auth=True)(detail)
