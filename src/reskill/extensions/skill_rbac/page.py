"""The `/skill-rbac` admin page.

Editing is gated by `[extension.skill_rbac] admin_users`: the page is not self-service, and no form
on it can grant the caller a role. Each role is a disclosure whose body is the deployment's skill
tree; a checkbox is the projection of one skill's grant on that role, and checking a directory node
grants or revokes every skill under it. Creating roles and assigning a role to a user stay as the
small forms beside the tree.
"""

from __future__ import annotations

from typing import Any

from reflux import Context
from reflux.sdk import h
from reflux.sdk import Source
from reflux.sdk.types import Accrete

from .state import POLICY, is_admin, source

PAGE = "/skill-rbac"
NOTE_SLOT = "skill_rbac.note"
STATE_SLOT = "skill_rbac.state"

# The row's checkbox is a projection into the row node's wire shape (ADR 0063): the first child of
# a row entry is a data-only `payload` node carrying the bool, so the tree reads and draws it.
CHECK_POINTER = "$.children.0.value"

__all__ = ["PAGE", "apply_check", "assign", "create_role", "page", "refresh", "unassign"]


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


def _catalog_names(ctx: Context) -> list[str]:
    """The deployment's skill names from the active provider, unfiltered (the admin view).

    `skill.catalog` is dispatched with `context=None`, which providers answer with the raw catalog.
    Names are paths (`a/b`): `skills_tree` nests by prefix, a flat provider is one level.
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
    return sorted(by_name)


def _tree_rows(names: list[str], allow: set[str]) -> list[Accrete]:
    """Dense tree rows: each skill/prefix entry carries a `payload` bool as its first child.

    The tree's `check` pointer reads that bool, so a skill's box reflects the current role's grant;
    a branch row's box is the fold of its subtree (the component derives it, the stored bool is
    ignored for rows with children).
    """
    known = set(names)
    rows: list[Accrete] = []
    seen: set[str] = set()
    for name in names:
        parts = name.split("/")
        for depth in range(1, len(parts)):
            prefix = "/".join(parts[:depth])
            if prefix in seen or prefix in known:
                continue
            seen.add(prefix)
            rows.append(
                h.entry(
                    h.payload(value=False),
                    h.text(parts[depth - 1], variant="muted", classes=["text-sm"]),
                    id=prefix,
                    classes=["rx-skill-rbac-row"],
                )
            )
        if name in seen:
            continue
        seen.add(name)
        rows.append(
            h.entry(
                h.payload(value=name in allow),
                h.text(parts[-1], classes=["text-sm"]),
                id=name,
                classes=["rx-skill-rbac-row"],
            )
        )
    return rows


def apply_check(ctx: Context, role_id: str, payload: Any) -> bool:
    """Apply one tree `check` gesture to a role's grants; `T` grants and `F` revokes the subtree.

    The path is a skill name or a directory prefix: every skill equal to it or under it is affected,
    which is the `tree` fold rule made persistent (a checked branch means the whole subtree).
    Returns whether the role's grant set changed.
    """
    if not is_admin(ctx.user):
        return False
    if not isinstance(payload, dict) or payload.get("op") != "check":
        return False
    path = str(payload.get("path") or "").strip("/")
    state = str(payload.get("state") or "")
    if not path or state not in ("T", "F"):
        return False
    under = {name for name in _catalog_names(ctx) if name == path or name.startswith(path + "/")}
    if not under:
        return False
    src = POLICY.source
    snapshot = POLICY.refresh(force=True)
    if src is None or snapshot is None:
        return False
    role = snapshot.roles.get(role_id)
    if role is None:
        return False
    current = set(role.allow)
    updated = current | under if state == "T" else current - under
    if updated == current:
        return False
    src.set_role_skills(role_id, updated)
    POLICY.refresh(force=True)
    return True


def _role_block(ctx: Context, role: Any, names: list[str]) -> Accrete:
    rows = _tree_rows(names, set(role.allow))

    def on_check(value: Any, rid: str = role.id) -> None:
        if apply_check(ctx, rid, value):
            ctx.go(PAGE)

    label = role.name or role.id
    head = h.frame(
        h.text(label, classes=["rx-skill-rbac-role-title"]),
        h.text(f"{len(role.allow)} 个技能", variant="muted", classes=["text-sm"]),
        horizontal=True,
        classes=["rx-skill-rbac-role-head"],
    )
    body: Accrete = (
        h.tiles(
            *rows,
            tree=True,
            check=CHECK_POINTER,
            guides=True,
            indent="0.7rem",
            classes=["rx-skill-rbac-tree"],
            sink=on_check,
            id=f"skill-rbac-tree-{role.id}",
        )
        if rows
        else h.text("没有技能（没有启用的 skill provider）", variant="muted")
    )
    return h.frame(
        body,
        head=head,
        open={"toggle": False},
        classes=["rx-skill-rbac-role", "is-card"],
        id=f"skill-rbac-role-{role.id}",
    )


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
        names = _catalog_names(ctx)
        snapshot = POLICY.refresh()
        roles = [] if snapshot is None else sorted(snapshot.roles.values(), key=lambda item: item.id)
        body.append(h.text("角色", variant="heading-2"))
        body.append(
            h.frame(
                _form(ctx, "create", "创建角色", [("role", "角色名")]),
                _form(ctx, "assign", "指派角色", [("user", "用户名"), ("role", "角色名")]),
                _form(ctx, "unassign", "撤销指派", [("user", "用户名"), ("role", "角色名")]),
                grid={"grid-template-columns": "1fr 1fr", "gap": "12px"},
                id="rbac-forms",
            )
        )
        body.extend(_role_block(ctx, role, names) for role in roles)
        if not roles:
            body.append(h.text("尚无角色", variant="muted"))
        body.append(
            h.loom(
                h.button("重载"),
                sink=ctx.slot / "skill_rbac" / "refresh",
                submit=["button"],
                id="rbac-refresh",
            )
        )
    body.append(h.text(source=Source(slot=NOTE_SLOT), id=NOTE_SLOT))
    ctx.slot(STATE_SLOT).set(h.text(_summary()))
    return h.frame(*body, id="skill-rbac-page", grid={"grid-template-rows": "auto", "gap": "12px"})
