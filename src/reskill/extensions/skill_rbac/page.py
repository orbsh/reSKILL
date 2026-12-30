"""The `/skill-rbac` admin page.

Editing is gated by `[extension.skill_rbac] admin_users`: the page is not self-service, and no form
on it can grant the caller a role. The tree editor (drag, delete, checkbox) waits for fluxen's
`tree` node; this page edits the same model through small forms, so the data does not change when
the tree lands.
"""

from __future__ import annotations

from typing import Any

from reflux import Context
from reflux.sdk import h
from reflux.sdk.types import Accrete, Source

from .state import POLICY, is_admin, source

PAGE = "/skill-rbac"
NOTE_SLOT = "skill_rbac.note"
STATE_SLOT = "skill_rbac.state"

__all__ = ["PAGE", "assign", "create_role", "grant", "page", "refresh", "revoke", "unassign"]


def _note(ctx: Context, text: str) -> None:
    ctx.slot(NOTE_SLOT).set(h.text(text, variant="muted"))


def _data(frame: dict[str, Any]) -> dict[str, str]:
    data = frame.get("data")
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value).strip() for key, value in data.items() if value is not None}


def _guard(ctx: Context) -> bool:
    if is_admin(ctx.user):
        return True
    _note(ctx, "需要管理员权限：[extension.skill_rbac] admin_users")
    return False


def _summary() -> str:
    status = POLICY.status()
    if status["source"] is None:
        return "数据源：未加载（等待 rbac.source 扩展；当前拒绝全部技能）"
    parts = [
        f"数据源：{status['source']}",
        f"版本：{status['version']}",
        f"角色：{status['roles']}",
        f"组：{status['groups']}",
    ]
    if status["error"]:
        parts.append(f"错误：{status['error']}")
    return " · ".join(parts)


def _roles_text() -> str:
    snapshot = POLICY.refresh()
    if snapshot is None:
        return "尚无角色（或数据源不可用）"
    lines: list[str] = []
    for role in sorted(snapshot.roles.values(), key=lambda item: item.id):
        allow = ", ".join(sorted(role.allow)) or "—"
        lines.append(f"{role.id}：{allow}")
    group_roles = ", ".join(sorted(snapshot.group_roles)) or "—"
    lines.append(f"组角色：{group_roles}")
    for warning in snapshot.warnings[:5]:
        lines.append(f"警告：{warning}")
    return "\n".join(lines)


def _form(ctx: Context, action: str, label: str, fields: list[tuple[str, str]]) -> Accrete:
    inputs = [
        h.input(tag=tag, id=f"rbac-{action}-{tag}", placeholder=placeholder) for tag, placeholder in fields
    ]
    return h.loom(
        *inputs,
        h.button(label),
        sink=ctx.slot / "skill_rbac" / action,
        submit=["enter", "button"],
        reset="clear",
        id=f"rbac-{action}",
    )


async def create_role(ctx: Context, frame: dict[str, Any]) -> None:
    if not _guard(ctx):
        return
    name = _data(frame).get("role")
    if not name:
        _note(ctx, "请输入角色名")
        return
    src = await source(ctx.app.hooks)
    if src is None:
        _note(ctx, "数据源未加载")
        return
    try:
        src.create_role(name)
    except Exception as exc:  # noqa: BLE001 - the page reports, it does not crash the turn
        _note(ctx, f"创建失败：{exc}")
        return
    POLICY.refresh(force=True)
    _note(ctx, f"已创建角色 {name}")
    ctx.go(PAGE)


async def grant(ctx: Context, frame: dict[str, Any]) -> None:
    await _set_skill(ctx, frame, grant=True)


async def revoke(ctx: Context, frame: dict[str, Any]) -> None:
    await _set_skill(ctx, frame, grant=False)


async def _set_skill(ctx: Context, frame: dict[str, Any], *, grant: bool) -> None:
    if not _guard(ctx):
        return
    data = _data(frame)
    role_id, skill = data.get("role", ""), data.get("skill", "")
    if not role_id or not skill:
        _note(ctx, "需要角色名和技能名")
        return
    src = await source(ctx.app.hooks)
    if src is None:
        _note(ctx, "数据源未加载")
        return
    snapshot = POLICY.refresh(force=True)
    if snapshot is None or role_id not in snapshot.roles:
        _note(ctx, f"角色不存在：{role_id}")
        return
    names = set(snapshot.roles[role_id].allow)
    (names.add if grant else names.discard)(skill)
    src.set_role_skills(role_id, names)
    POLICY.refresh(force=True)
    _note(ctx, f"{'已授予' if grant else '已撤销'} {role_id} → {skill}")
    ctx.go(PAGE)


async def assign(ctx: Context, frame: dict[str, Any]) -> None:
    if not _guard(ctx):
        return
    data = _data(frame)
    user_id, role_id = data.get("user", ""), data.get("role", "")
    if not user_id or not role_id:
        _note(ctx, "需要用户名和角色名")
        return
    src = await source(ctx.app.hooks)
    if src is None:
        _note(ctx, "数据源未加载")
        return
    snapshot = POLICY.refresh(force=True)
    if snapshot is None or role_id not in snapshot.roles:
        _note(ctx, f"角色不存在：{role_id}")
        return
    src.assign_user_role(user_id, role_id)
    POLICY.refresh(force=True)
    _note(ctx, f"已指派 {user_id} → {role_id}")
    ctx.go(PAGE)


async def unassign(ctx: Context, frame: dict[str, Any]) -> None:
    if not _guard(ctx):
        return
    data = _data(frame)
    user_id, role_id = data.get("user", ""), data.get("role", "")
    if not user_id or not role_id:
        _note(ctx, "需要用户名和角色名")
        return
    src = await source(ctx.app.hooks)
    if src is None:
        _note(ctx, "数据源未加载")
        return
    src.revoke_user_role(user_id, role_id)
    POLICY.refresh(force=True)
    _note(ctx, f"已撤销 {user_id} → {role_id}")
    ctx.go(PAGE)


async def refresh(ctx: Context, frame: dict[str, Any]) -> None:
    POLICY.refresh(force=True)
    _note(ctx, "已重载角色图")
    ctx.go(PAGE)


def _catalog_rows(ctx: Context) -> list[Accrete]:
    """The skill tree this deployment serves, as tree rows: names and paths from the provider.

    The page is the admin view, not a user view: `skill.catalog` is dispatched with `context=None`,
    which the providers answer with the unfiltered catalog. The rows are paths (`a/b`), so
    `skills_tree` nests by prefix and a flat provider draws one level.
    """
    try:
        groups = ctx.app.hooks.dispatch_blocking("skill.catalog", None)
    except Exception:  # noqa: BLE001 - a broken provider is a muted note, not a crashed page
        return []
    by_name: dict[str, Any] = {}
    for group in groups or []:
        for spec in group or []:
            name = str(getattr(spec, "name", "") or "").strip("/")
            if name:
                by_name.setdefault(name, spec)
    rows: list[Accrete] = []
    seen: set[str] = set()
    for name in sorted(by_name):
        parts = name.split("/")
        for depth in range(1, len(parts)):
            prefix = "/".join(parts[:depth])
            if prefix in seen or prefix in by_name:
                continue
            seen.add(prefix)
            rows.append(h.entry(h.text(parts[depth - 1], variant="muted"), id=prefix))
        if name in seen:
            continue
        seen.add(name)
        rows.append(h.entry(h.text(parts[-1]), id=name))
    return rows


def page(ctx: Context, match: Any) -> Accrete:
    who = ctx.user or "匿名"
    admin = is_admin(ctx.user)
    body: list[Accrete] = [
        h.text("技能权限（RBAC）", variant="heading-1"),
        h.text(f"用户：{who}　{'管理员' if admin else '只读'}", variant="muted"),
        h.text(source=Source(slot=STATE_SLOT), id=STATE_SLOT),
        h.text(_roles_text(), variant="muted"),
    ]
    if admin:
        skill_rows = _catalog_rows(ctx)
        body.extend(
            [
                h.text("技能树（来自 skill provider）", variant="heading-2"),
                (
                    h.tree(*skill_rows, guides=True, id="skill-rbac-skills")
                    if skill_rows
                    else h.text("没有技能（没有启用的 skill provider）", variant="muted")
                ),
                h.frame(
                    _form(ctx, "create", "创建角色", [("role", "角色名")]),
                    _form(
                        ctx,
                        "grant",
                        "授予技能",
                        [("role", "角色名"), ("skill", "技能名，例如 frontend/react")],
                    ),
                    _form(ctx, "revoke", "撤销技能", [("role", "角色名"), ("skill", "技能名")]),
                    _form(ctx, "assign", "指派角色", [("user", "用户名"), ("role", "角色名")]),
                    _form(ctx, "unassign", "撤销指派", [("user", "用户名"), ("role", "角色名")]),
                    grid={"grid-template-columns": "1fr 1fr", "gap": "12px"},
                    id="rbac-forms",
                ),
                h.loom(
                    h.button("重载"),
                    sink=ctx.slot / "skill_rbac" / "refresh",
                    submit=["button"],
                    id="rbac-refresh",
                ),
            ]
        )
    body.append(h.text(source=Source(slot=NOTE_SLOT), id=NOTE_SLOT))
    ctx.slot(STATE_SLOT).set(h.text(_summary()))
    return h.frame(*body, id="skill-rbac-page", grid={"grid-template-rows": "auto", "gap": "12px"})
