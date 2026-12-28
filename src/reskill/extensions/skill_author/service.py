"""Authoring operations for personal skills (ADR 0011)."""

from __future__ import annotations

import re
from typing import Any

from .contract import SkillBundle, SkillSummary, UserSkillStore
from .personal_skill import is_generated

__all__ = ["SkillAuthorService", "render_skill_md", "VALID_NAME"]

VALID_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_INSTRUCTIONS = 20000


def render_skill_md(description: str, instructions: str) -> str:
    desc = " ".join(str(description or "").split())
    if not desc:
        raise ValueError("description 不能为空")
    body = str(instructions or "").strip()
    if not body:
        raise ValueError("instructions 不能为空")
    if len(body) > MAX_INSTRUCTIONS:
        raise ValueError(f"instructions 超过 {MAX_INSTRUCTIONS} 字符")
    return f"---\ndescription: {desc}\ngenerated: true\n---\n\n{body}\n"


def _validate_bundle(bundle: SkillBundle) -> None:
    if "SKILL.md" not in bundle.files:
        raise ValueError("SKILL.md is required")
    if len(bundle.files) > 32:
        raise ValueError("too many files")
    text = bundle.files.get("SKILL.md")
    if isinstance(text, bytes):
        text = text.decode("utf-8")
    if not str(text).startswith("---"):
        raise ValueError("SKILL.md must start with frontmatter")
    if "scripts/" in bundle.files:
        raise ValueError("generated skills are instruction-only")


class SkillAuthorService:
    """Validated create/patch/delete for one owner's personal skills."""

    def __init__(self, store: UserSkillStore, writers: list[str] | None = None) -> None:
        self.store = store
        self.writers = set(writers or [])

    def allowed(self, user: str | None) -> bool:
        return bool(user) and str(user) in self.writers

    def list_for(self, user: str) -> list[SkillSummary]:
        if not self.allowed(user):
            raise PermissionError("当前用户没有生成技能的权限")
        return self.store.list(user)

    def create(self, user: str, name: str, description: str, instructions: str) -> SkillSummary:
        if not self.allowed(user):
            raise PermissionError("当前用户没有生成技能的权限")
        if not VALID_NAME.match(str(name or "").strip()):
            raise ValueError("技能名只能使用字母、数字、点、下划线和连字符")
        if self.store.get(user, name) is not None:
            raise ValueError(f"技能已存在：{name}")
        bundle = SkillBundle(
            name=name,
            description=" ".join(str(description or "").split()),
            files={"SKILL.md": render_skill_md(description, instructions)},
        )
        _validate_bundle(bundle)
        return self.store.put(user, name, bundle)

    def _generated(self, user: str, name: str) -> SkillBundle:
        bundle = self.store.get(user, name)
        if bundle is None:
            raise ValueError(f"技能不存在：{name}")
        if not is_generated(bundle.files):
            raise PermissionError("只能修改自己生成的技能")
        return bundle

    def patch(self, user: str, name: str, old_text: str, new_text: str) -> SkillSummary:
        if not self.allowed(user):
            raise PermissionError("当前用户没有生成技能的权限")
        bundle = self._generated(user, name)
        text = bundle.files["SKILL.md"]
        if isinstance(text, bytes):
            text = text.decode("utf-8")
        old = str(old_text or "")
        if not old:
            raise ValueError("old_text 不能为空")
        count = str(text).count(old)
        if count != 1:
            raise ValueError(f"old_text 必须唯一匹配，实际匹配 {count} 次")
        files = dict(bundle.files)
        files["SKILL.md"] = str(text).replace(old, str(new_text or ""), 1)
        updated = SkillBundle(name=bundle.name, description=bundle.description, files=files)
        _validate_bundle(updated)
        return self.store.put(user, name, updated)

    def delete(self, user: str, name: str) -> bool:
        if not self.allowed(user):
            raise PermissionError("当前用户没有生成技能的权限")
        self._generated(user, name)
        return self.store.delete(user, name)

    def write_reference(self, user: str, name: str, path: str, content: str) -> SkillSummary:
        if not self.allowed(user):
            raise PermissionError("当前用户没有生成技能的权限")
        bundle = self._generated(user, name)
        raw = str(path or "").strip()
        if raw.startswith("references/"):
            raw = raw[len("references/") :]
        if not raw or "/" in raw or "\\" in raw or raw.startswith("."):
            raise ValueError("reference_path 必须是 references/ 下的文件名")
        files = dict(bundle.files)
        files[f"references/{raw}"] = str(content or "")
        updated = SkillBundle(name=bundle.name, description=bundle.description, files=files)
        _validate_bundle(updated)
        return self.store.put(user, name, updated)
