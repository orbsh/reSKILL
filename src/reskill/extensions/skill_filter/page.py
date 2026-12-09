"""Configuration page for the template permission store.

The page is deliberately small: one user (the authenticated page owner), a skill name, and the
allow/deny action. The store is in memory; the provider reads it on the next request. A persistent
implementation swaps `STORE` for another `SkillPermissionStore` without changing this page's
uplinks.
"""

from __future__ import annotations

from typing import Any

from reflux import Context
from reflux.sdk import h
from reflux.sdk.types import Accrete, Source

from reskill.core.ext.hooks import dispatch
from reskill.core.ext.skill import SkillCatalogEvent

from .store import STORE

__all__ = ["PAGE", "SLOT", "allow", "deny", "page", "reset", "state"]

PAGE = "/skill-permissions"
SLOT = "skill_permissions.note"
STATE_SLOT = "skill_permissions.state"


def state(ctx: Context) -> str:
    """A short human-readable summary of this user's current store entry."""
    allowed = STORE.allowed(ctx.user)
    if allowed is None:
        return "未设置：默认全部允许"
    if not allowed:
        return "已禁止全部技能"
    return "允许：" + ", ".join(sorted(allowed))


def _note(ctx: Context, text: str) -> None:
    ctx.slot(SLOT).set(h.text(text, variant="muted"))
    ctx.slot(STATE_SLOT).set(h.text(state(ctx)))


async def _catalog_names() -> set[str]:
    """Ask the active provider for all names; the config page is an admin view, not a user view."""
    results = await dispatch("skill.catalog", SkillCatalogEvent(context=None))
    names: set[str] = set()
    for result in results:
        for spec in result or []:
            name = getattr(spec, "name", None)
            if name:
                names.add(str(name))
    return names


def _field(frame: dict[str, Any]) -> str:
    data = frame.get("data")
    if not isinstance(data, dict):
        return ""
    return str(data.get("skill") or "").strip()


async def allow(ctx: Context, frame: dict[str, Any]) -> None:
    name = _field(frame)
    if not ctx.user:
        _note(ctx, "需要登录后才能修改权限")
        return
    if not name:
        _note(ctx, "请输入技能名")
        return
    current = STORE.allowed(ctx.user)
    names = set(current) if current is not None else await _catalog_names()
    if name not in names and current is None:
        # An unknown name is not a catalog name; do not invent an allowlist entry.
        catalog = await _catalog_names()
        if name not in catalog:
            _note(ctx, f"技能不存在：{name}")
            return
        names = catalog
    names.add(name)
    STORE.set_allowed(ctx.user, names)
    _note(ctx, f"已允许 {name}（当前用户，内存中）")


async def deny(ctx: Context, frame: dict[str, Any]) -> None:
    name = _field(frame)
    if not ctx.user:
        _note(ctx, "需要登录后才能修改权限")
        return
    if not name:
        _note(ctx, "请输入技能名")
        return
    current = STORE.allowed(ctx.user)
    names = set(current) if current is not None else await _catalog_names()
    if name not in names:
        _note(ctx, f"{name} 当前不在允许列表里")
        return
    names.discard(name)
    STORE.set_allowed(ctx.user, names)
    _note(ctx, f"已禁止 {name}（当前用户，内存中）")


def reset(ctx: Context, frame: dict[str, Any]) -> None:
    if not ctx.user:
        _note(ctx, "需要登录后才能修改权限")
        return
    STORE.set_allowed(ctx.user, None)
    _note(ctx, "已恢复默认：全部允许")


def _form(ctx: Context, action: str, label: str, placeholder: str) -> Accrete:
    return h.loom(
        h.input(tag="skill", id=f"perm-skill-{action}", placeholder=placeholder),
        h.button(label),
        sink=ctx.slot / "skill_permissions" / action,
        submit=["enter", "button"],
        reset="clear",
        id=f"perm-{action}",
    )


def page(ctx: Context, match: Any) -> Accrete:
    """One page, scoped to the authenticated page owner's in-memory entry."""
    who = ctx.user or "匿名"
    ctx.slot(STATE_SLOT).set(h.text(state(ctx)))
    return h.frame(
        h.text("技能权限", variant="heading-1"),
        h.text(f"用户：{who}", variant="muted"),
        h.text(
            "这是内置模板页。允许/禁止只写入进程内存，下一次 prompt 和工具调用立即生效，"
            "不会扫描文件系统，也不会持久化。允许空集合表示禁止全部；恢复默认表示全部允许。",
            variant="muted",
        ),
        h.text(source=Source(slot=STATE_SLOT), id=STATE_SLOT),
        h.frame(
            _form(ctx, "allow", "允许", "技能名，例如 frontend/react"),
            _form(ctx, "deny", "禁止", "技能名"),
            grid={"grid-template-columns": "1fr 1fr", "gap": "12px"},
            id="permission-forms",
        ),
        h.loom(
            h.button("全部允许"),
            sink=ctx.slot / "skill_permissions" / "reset",
            submit=["button"],
            id="permission-reset",
        ),
        h.text(source=Source(slot=SLOT), id=SLOT),
        id="skill-permissions-page",
        grid={"grid-template-rows": "auto auto auto auto auto auto", "gap": "12px"},
    )
