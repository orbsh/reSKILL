"""skill_author: user-generated instruction skills, owner-scoped and storage-agnostic (ADR 0011).

The extension owns the personal skill store (file or SQLite backend behind `UserSkillStore`), the
authoring LLM tools, and the `skill.personal` overlay consumed by the skill providers. It never
writes into the shared skill roots and never generates executable code.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from reskill.core.ext.tools import ToolSpec

from .contract import SkillBundle, UserSkillHook, UserSkillStore
from .db_store import SQLiteUserSkillStore
from .file_store import FileUserSkillStore
from .personal_skill import PersonalSkill
from .service import SkillAuthorService

__all__ = ["SkillAuthorConfig", "register"]


class SkillAuthorConfig(BaseModel):
    backend: Literal["file", "sqlite"] = "file"
    root: str = "user-skills"
    database: str = ".reskill/user-skills.sqlite3"
    writers: list[str] = Field(default_factory=list)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def register(api) -> None:
    api.hooks.extend("user_skill", UserSkillHook)
    config = api.config(SkillAuthorConfig)
    store: UserSkillStore
    if config.backend == "sqlite":
        store = SQLiteUserSkillStore(config.database)
    else:
        store = FileUserSkillStore(config.root)
    resolved: list[UserSkillStore] = [store]

    @api.hooks.user_skill.store(priority=1000)
    async def default_store() -> UserSkillStore:
        return store

    async def bind_store() -> None:
        found = await api.hooks.user_skill.store[()]
        if found is None:
            raise RuntimeError("user_skill.store returned no store")
        resolved[0] = found

    def close_store() -> None:
        close = getattr(resolved[0], "close", None)
        if callable(close):
            close()

    api.app.startup(bind_store)
    api.app.shutdown(close_store)

    service = SkillAuthorService(store, config.writers)

    @api.hooks.skill.personal
    async def personal(ctx: Any) -> list[PersonalSkill]:
        user = getattr(ctx, "user", None) or getattr(ctx, "user_id", None)
        if not user:
            return []
        try:
            summaries = resolved[0].list(str(user))
        except Exception:
            return []
        loaded: list[PersonalSkill] = []
        for summary in summaries:
            bundle = resolved[0].get(str(user), summary.name)
            if bundle is not None:
                loaded.append(PersonalSkill(str(user), bundle))
        return loaded

    def _context(agent: Any, ctx: Any) -> tuple[str | None, str | None]:
        context = getattr(agent, "context", None) or ctx
        return getattr(context, "user_id", None), getattr(context, "session_id", None)

    @api.hooks.llm.tools
    async def tools(ctx: Any, agent: Any = None, message: str = "") -> list[ToolSpec]:
        user_id, _session_id = _context(agent, ctx)
        if not user_id or not service.allowed(str(user_id)):
            return []

        def create_skill(args: dict[str, Any]) -> str:
            try:
                summary = service.create(
                    str(user_id),
                    str(args.get("name") or ""),
                    str(args.get("description") or ""),
                    str(args.get("instructions") or ""),
                )
            except Exception as exc:  # noqa: BLE001 - tool failure is a tool result
                return _json({"error": str(exc)})
            return _json({"ok": True, "name": f"personal/{summary.name}", "revision": summary.revision})

        def patch_skill(args: dict[str, Any]) -> str:
            try:
                summary = service.patch(
                    str(user_id),
                    str(args.get("name") or ""),
                    str(args.get("old_text") or ""),
                    str(args.get("new_text") or ""),
                )
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"ok": True, "name": f"personal/{summary.name}", "revision": summary.revision})

        def delete_skill(args: dict[str, Any]) -> str:
            try:
                removed = service.delete(str(user_id), str(args.get("name") or ""))
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"ok": True, "deleted": removed})

        def write_skill_reference(args: dict[str, Any]) -> str:
            try:
                summary = service.write_reference(
                    str(user_id),
                    str(args.get("name") or ""),
                    str(args.get("reference_path") or ""),
                    str(args.get("content") or ""),
                )
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"ok": True, "name": f"personal/{summary.name}", "revision": summary.revision})

        return [
            ToolSpec(
                name="create_skill",
                description=(
                    "创建一个属于当前用户的说明型技能（SKILL.md + 可选 references），下次可在个人技能中加载使用；"
                    "不要记录一次性事实、密钥或猜测。技能名使用字母数字。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                        "instructions": {"type": "string", "description": "Markdown 正文"},
                    },
                    "required": ["name", "description", "instructions"],
                },
                handler=create_skill,
            ),
            ToolSpec(
                name="patch_skill",
                description="对当前用户自己生成的个人技能做唯一文本替换（old_text 必须在技能中存在且唯一）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "old_text": {"type": "string"},
                        "new_text": {"type": "string"},
                    },
                    "required": ["name", "old_text", "new_text"],
                },
                handler=patch_skill,
            ),
            ToolSpec(
                name="delete_skill",
                description="删除当前用户自己生成的一个个人技能。",
                parameters={
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
                handler=delete_skill,
            ),
            ToolSpec(
                name="write_skill_reference",
                description="为当前用户自己生成的个人技能写入 references/ 下的一个参考文档。",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "reference_path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["name", "reference_path", "content"],
                },
                handler=write_skill_reference,
            ),
        ]

    @api.hooks.llm.system_prompt
    async def system_prompt(ctx: Any, agent: Any = None, message: str = "") -> str:
        user_id, _session_id = _context(agent, ctx)
        if not user_id or not service.allowed(str(user_id)):
            return ""
        return (
            "如果这次任务形成了可复用的流程，或者用户明确要求记住/保存一种做法，可以调用 create_skill "
            "创建一个属于当前用户的个人技能（只写 SKILL.md 说明，不生成代码）；已有个人技能需要补充时"
            "优先用 patch_skill，不要重复创建同名技能，不要保存密钥、一次性用户事实或猜测。"
        )
