"""The `/skill-rbac` admin page: user tree and role list tabs (the user tab is first and default).

The page has two tabs, with the user tab first and as the default. The user tab draws the
organization forest as a tree; each organization row carries its granted roles as removable
chips inside a compact chips shell loom (`classes=["chips", "round"]`), with a `+` picker
opening the role chooser. The role tab is a role list with a trailing `+` that opens a compact
two-field form (name required, description optional) shown inline as a capsule; each row can be edited or deleted, and
editing a role opens its skill-grant tree below the list. Direct per-user assignments are
intentionally not part of this page yet.

Editing is gated by `[extension.skill_rbac] admin_users`: the page is not self-service, and no
form on it can grant the caller a role.
"""

from __future__ import annotations

from typing import Any, Callable

from reflux import Context
from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.icons import icon

from .state import POLICY, is_admin, source

PAGE = "/skill-rbac"
NOTE_SLOT = "skill_rbac.note"
STATE_SLOT = "skill_rbac.state"

_DEFAULT_TAB = "users"
_TABS = (("users", "用户"), ("roles", "角色"))

# The row's checkbox is a projection into the row node's wire shape (ADR 0063): the first child of
# a row entry is a data-only `payload` node carrying the bool, so the tree reads and draws it.
CHECK_POINTER = "$.children.0.value"

__all__ = [
    "PAGE",
    "apply_check",
    "create_role",
    "delete_role",
    "page",
    "refresh",
    "update_role",
]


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


async def _ready_source(ctx: Context) -> Any | None:
    found = POLICY.source
    if found is None:
        found = await source(ctx.app.hooks)
    return found


async def _create_role(ctx: Context, data: dict[str, str]) -> None:
    if not _guard(ctx):
        return
    name = data.get("name") or data.get("role") or ""
    description = data.get("description", "")
    if not name:
        _note(ctx, "请输入角色名")
        return
    src = await _ready_source(ctx)
    if src is None:
        _note(ctx, "数据源未加载")
        return
    snapshot = POLICY.refresh(force=True)
    if snapshot is not None and any(
        role.id == name or role.name == name for role in snapshot.roles.values()
    ):
        _note(ctx, f"角色已存在：{name}")
        return
    try:
        src.create_role(name, description)
    except Exception as exc:  # noqa: BLE001 - the page reports, it does not crash the turn
        _note(ctx, f"创建失败：{exc}")
        return
    POLICY.refresh(force=True)
    _note(ctx, f"已创建角色 {name}")
    ctx.data.pop("rbac_creating_role", None)
    ctx.go(PAGE)


async def create_role(ctx: Context, frame: dict[str, Any]) -> None:
    await _create_role(ctx, _data(frame))


async def _update_role(ctx: Context, role_id: str, data: dict[str, str]) -> None:
    if not _guard(ctx):
        return
    name = data.get("name") or data.get("role") or ""
    description = data.get("description", "")
    if not name:
        _note(ctx, "请输入角色名")
        return
    src = await _ready_source(ctx)
    if src is None:
        _note(ctx, "数据源未加载")
        return
    snapshot = POLICY.refresh(force=True)
    if snapshot is None or role_id not in snapshot.roles:
        _note(ctx, f"角色不存在：{role_id}")
        return
    try:
        src.update_role(role_id, name=name, description=description)
    except Exception as exc:  # noqa: BLE001
        _note(ctx, f"保存失败：{exc}")
        return
    POLICY.refresh(force=True)
    _note(ctx, f"已保存角色 {name}")
    ctx.go(PAGE)


async def update_role(ctx: Context, frame: dict[str, Any]) -> None:
    data = _data(frame)
    await _update_role(ctx, data.get("role_id", ""), data)


async def _delete_role(ctx: Context, role_id: str) -> None:
    if not _guard(ctx):
        return
    src = await _ready_source(ctx)
    if src is None:
        _note(ctx, "数据源未加载")
        return
    try:
        src.delete_role(role_id)
    except Exception as exc:  # noqa: BLE001
        _note(ctx, f"删除失败：{exc}")
        return
    if ctx.data.get("rbac_edit_role") == role_id:
        ctx.data.pop("rbac_edit_role", None)
    if ctx.data.get("rbac_delete_role") == role_id:
        ctx.data.pop("rbac_delete_role", None)
    POLICY.refresh(force=True)
    _note(ctx, f"已删除角色 {role_id}")
    ctx.go(PAGE)


async def delete_role(ctx: Context, frame: dict[str, Any]) -> None:
    await _delete_role(ctx, _data(frame).get("role_id", ""))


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


def _catalog_tree(ctx: Context) -> list[dict[str, Any]]:
    """Directory tree rows from the active provider, when it offers one.

    `dispatch_blocking` returns one result per handler, so a single `skill.tree` handler yields
    `[rows]`, not `rows`; unwrap list results before reading rows.
    """
    try:
        results = ctx.app.hooks.dispatch_blocking("skill.tree", None)
    except Exception:  # noqa: BLE001 - no tree handler is the flat fallback
        return []
    rows: list[Any] = []
    for result in results or []:
        if isinstance(result, list):
            rows.extend(result)
        elif isinstance(result, dict):
            rows.append(result)
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("id") or "").strip("/")
        if not rid:
            continue
        skill = row.get("skill")
        out.append(
            {
                "id": rid,
                "label": str(row.get("label") or rid.rsplit("/", 1)[-1]),
                "skill": str(skill) if skill else None,
            }
        )
    return out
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


def _tree_rows_from_tree(nodes: list[dict[str, Any]], allow: set[str]) -> list[Accrete]:
    rows: list[Accrete] = []
    for node in nodes:
        skill = node.get("skill")
        rows.append(
            h.entry(
                h.payload(value=bool(skill and skill in allow)),
                h.text(
                    node["label"],
                    variant="muted" if not skill else None,
                    classes=["text-sm"],
                ),
                id=node["id"],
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
    if not isinstance(payload, dict) or "op" in payload:
        return False
    path = str(payload.get("path") or "").strip("/")
    state = str(payload.get("state") or "")
    if not path or state not in ("T", "F"):
        return False
    nodes = _catalog_tree(ctx)
    if nodes:
        under = {
            str(node["skill"])
            for node in nodes
            if node.get("skill")
            and (node["id"] == path or node["id"].startswith(path + "/"))
        }
    else:
        under = {
            name for name in _catalog_names(ctx) if name == path or name.startswith(path + "/")
        }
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


def _compact_field(
    label: str,
    placeholder: str,
    tag: str,
    *,
    value: Any = None,
    id: str | None = None,
) -> Accrete:
    """A field shell whose label sits on the border and whose hint is the input placeholder."""
    return h.frame(
        h.input(
            tag=tag,
            id=f"{id}-input" if id else None,
            slot={'placeholder': placeholder, 'value': {'default': value} if value is not None else None},
        ),
        head=h.text(label, variant="muted", classes=["text-sm", "rx-rbac-field-label"]),
        head_pos={"h": "left", "v": "top"},
        classes=["rx-rbac-field"],
        id=id,
    )


def _plus_trigger(id: str, on_click: Callable[[], None]) -> Accrete:
    """A + button needs a surrounding loom with `submit: [button]` to draw at all."""
    return h.loom(
        h.button(children=[icon("plus")], classes=["rx-rbac-plus"]),
        submit=["button"],
        id=id,
        dest={'value': lambda _value: on_click()},
    )


def _role_label(role: Any) -> str:
    return str(getattr(role, "name", "") or getattr(role, "id", ""))


def _groups(source_obj: Any) -> list[Any]:
    groups = getattr(source_obj, "groups", None)
    if callable(groups):
        try:
            return list(groups())
        except Exception:  # noqa: BLE001 - a broken source shows an empty tree, not a crashed page
            return []
    return []


def _group_children(groups: list[Any]) -> dict[str | None, list[Any]]:
    known = {group.id for group in groups}
    children: dict[str | None, list[Any]] = {}
    for group in groups:
        parent = group.parent if group.parent in known and group.parent != group.id else None
        children.setdefault(parent, []).append(group)
    for items in children.values():
        items.sort(key=lambda group: ((group.name or group.id).lower(), group.id))
    return children


def page(ctx: Context, match: Any) -> Accrete:
    who = ctx.user or "匿名"
    admin = is_admin(ctx.user)

    POLICY.refresh()
    body: list[Accrete] = [
        h.text(
            f"用户：{who}　{'管理员' if admin else '只读'}",
            variant="muted",
            classes=["text-sm", "rx-rbac-meta"],
        ),
        h.text(
            id=STATE_SLOT,
            variant="muted",
            classes=["text-sm", "rx-rbac-meta"],
            slot={'value': {'name': STATE_SLOT}},
        ),
    ]
    ctx.slot(STATE_SLOT).set(h.text(_summary(), variant="muted"))
    if not admin:
        body.append(h.text(id=NOTE_SLOT, slot={'value': {'name': NOTE_SLOT}}))
        return h.frame(
            h.frame(
                *body,
                variant="scroll-page",
                classes=["rx-rbac-content"],
                id="rbac-content",
            ),
            classes=["rx-rbac-page"],
            id="skill-rbac-page",
        )

    tab = ctx.data.get("rbac_tab")
    if tab not in {key for key, _ in _TABS}:
        tab = _DEFAULT_TAB

    def select_tab(key: str) -> None:
        if ctx.data.get("rbac_tab") != key:
            ctx.data["rbac_tab"] = key
            ctx.data.pop("rbac_delete_role", None)
            ctx.go(PAGE)

    def tab_button(key: str, label: str) -> Accrete:
        active = key == tab
        return h.loom(
            h.button(label, classes=["rx-rbac-tab", *(["is-active"] if active else [])]),
            submit=["button"],
            id=f"rbac-tab-{key}",
            dest={'value': lambda _value, target=key: select_tab(target)},
        )

    rail = h.frame(
        *(tab_button(key, label) for key, label in _TABS),
        classes=["rx-rbac-tabs"],
        id="rbac-tabs",
    )
    tab_body = _roles_tab(ctx) if tab == "roles" else _users_tab(ctx)
    content = h.frame(
        *body,
        *tab_body,
        h.text(id=NOTE_SLOT, slot={'value': {'name': NOTE_SLOT}}),
        variant="scroll-page",
        classes=["rx-rbac-content"],
        id="rbac-content",
    )
    return h.frame(
        rail,
        content,
        classes=["rx-rbac-page"],
        grid={
            "grid-template-columns": "1em minmax(0, 1fr)",
            "gap": "0.35em",
            "height": "100%",
            "min-height": "0",
        },
        id="skill-rbac-page",
    )


def _role_form(
    ctx: Context,
    *,
    values: dict[str, str] | None = None,
    role_id: str | None = None,
    on_cancel: Callable[[], None] | None = None,
) -> Accrete:
    values = values or {}
    editing = role_id is not None
    creating = not editing
    prefix = f"rbac-role-edit-{role_id}" if editing else "rbac-role-create"

    async def submit(value: Any, rid: str | None = role_id) -> None:
        data = value if isinstance(value, dict) else {}
        payload = {
            "name": str(data.get("name") or "").strip(),
            "description": str(data.get("description") or "").strip(),
        }
        if rid is None:
            await _create_role(ctx, payload)
        else:
            await _update_role(ctx, rid, payload)

    children: list[Accrete] = [
        _compact_field(
            "角色名",
            "例如：管理员",
            "name",
            value=values.get("name"),
            id=f"{prefix}-name",
        ),
        _compact_field(
            "描述",
            "可选，例如：可以查看全部技能",
            "description",
            value=values.get("description"),
            id=f"{prefix}-description",
        ),
        h.button("保存" if editing else "创建", classes=["rx-rbac-submit"]),
    ]
    if creating and on_cancel is not None:
        children.append(
            h.loom(
                h.button(children=[icon("close")], classes=["rx-rbac-icon-button"]),
                submit=["button"],
                id="rbac-role-create-cancel",
                dest={'value': lambda _value: on_cancel()},
                classes=["rx-rbac-role-cancel"],
            )
        )
    return h.loom(
        *children,
        submit=["enter", "button"],
        reset="keep" if editing else "clear",
        stack=editing,
        classes=["rx-rbac-role-form", *(["rx-rbac-role-creator"] if creating else [])],
        id="rbac-role-edit-form" if editing else "rbac-role-create-form",
        dest={'value': submit},
    )


def _roles_tab(ctx: Context) -> list[Accrete]:
    snapshot = POLICY.refresh()
    roles = [] if snapshot is None else sorted(snapshot.roles.values(), key=lambda item: item.id)
    names = _catalog_names(ctx)
    tree_nodes = _catalog_tree(ctx)
    edit_id = ctx.data.get("rbac_edit_role")
    pending_delete = ctx.data.get("rbac_delete_role")
    creating = bool(ctx.data.get("rbac_creating_role"))
    body: list[Accrete] = []

    def begin_create_role() -> None:
        ctx.data["rbac_creating_role"] = True
        ctx.data.pop("rbac_edit_role", None)
        ctx.data.pop("rbac_delete_role", None)
        ctx.go(PAGE)

    def cancel_create_role() -> None:
        ctx.data.pop("rbac_creating_role", None)
        ctx.go(PAGE)

    def begin_edit(role_id: str) -> None:
        if ctx.data.get("rbac_edit_role") == role_id:
            ctx.data.pop("rbac_edit_role", None)
        else:
            ctx.data["rbac_edit_role"] = role_id
        ctx.data.pop("rbac_delete_role", None)
        ctx.go(PAGE)

    def begin_delete(role_id: str) -> None:
        ctx.data["rbac_delete_role"] = role_id
        ctx.go(PAGE)

    def cancel_delete() -> None:
        ctx.data.pop("rbac_delete_role", None)
        ctx.go(PAGE)

    async def confirm_delete(role_id: str) -> None:
        await _delete_role(ctx, role_id)

    create_control: Accrete = (
        _role_form(ctx, on_cancel=cancel_create_role)
        if creating
        else _plus_trigger("rbac-role-create-plus", begin_create_role)
    )
    body.append(
        h.frame(
            h.text("角色", classes=["rx-rbac-section-title"]),
            create_control,
            horizontal=True,
            classes=["rx-rbac-section-head"],
        )
    )

    rows: list[Accrete] = []
    for role in roles:
        label = _role_label(role)
        subtitle = role.description or f"{len(role.allow)} 个技能"
        if pending_delete == role.id:
            actions = h.frame(
                h.text("删除角色？", variant="muted", classes=["text-sm"]),
                h.loom(
                    h.button(children=[icon("check")], classes=["rx-rbac-icon-button"]),
                    submit=["button"],
                    id=f"rbac-role-delete-confirm-{role.id}",
                    dest={'value': lambda _value, rid=role.id: confirm_delete(rid)},
                ),
                h.loom(
                    h.button(children=[icon("close")], classes=["rx-rbac-icon-button"]),
                    submit=["button"],
                    id=f"rbac-role-delete-cancel-{role.id}",
                    dest={'value': lambda _value: cancel_delete()},
                ),
                horizontal=True,
                classes=["rx-rbac-row-actions"],
            )
        else:
            actions = h.frame(
                h.loom(
                    h.button("删除", classes=["rx-rbac-row-action", "danger"]),
                    submit=["button"],
                    id=f"rbac-role-delete-{role.id}",
                    dest={'value': lambda _value, rid=role.id: begin_delete(rid)},
                ),
                horizontal=True,
                classes=["rx-rbac-row-actions"],
            )
        toggle = h.loom(
            h.button(
                children=[
                    h.text(label, classes=["rx-rbac-role-name"]),
                    h.text(subtitle, variant="muted", classes=["text-sm", "rx-rbac-role-desc"]),
                ],
                classes=["rx-rbac-role-toggle", "rx-rbac-role-info"],
            ),
            submit=["button"],
            id=f"rbac-role-toggle-{role.id}",
            dest={'value': lambda _value, rid=role.id: begin_edit(rid)},
        )
        rows.append(
            h.frame(
                toggle,
                actions,
                horizontal=True,
                classes=["rx-rbac-role-row", *(["is-selected"] if edit_id == role.id else [])],
                id=f"rbac-role-{role.id}",
            )
        )
        if edit_id == role.id:
            tree_rows = (
                _tree_rows_from_tree(tree_nodes, set(role.allow))
                if tree_nodes
                else _tree_rows(names, set(role.allow))
            )

            def on_check(value: Any, rid: str = role.id) -> None:
                if apply_check(ctx, rid, value):
                    ctx.go(PAGE)

            tree: Accrete = (
                h.tiles(
                    *tree_rows,
                    tree=True,
                    check=CHECK_POINTER,
                    indent="0.7rem",
                    classes=["rx-skill-rbac-tree"],
                    id=f"rbac-role-tree-{role.id}",
                    dest={'check': on_check},
                )
                if tree_rows
                else h.text("没有技能（没有启用的 skill provider）", variant="muted")
            )
            rows.append(
                h.frame(
                    _role_form(
                        ctx,
                        values={"name": role.name or role.id, "description": role.description},
                        role_id=role.id,
                    ),
                    h.text("技能授权", variant="muted", classes=["text-sm", "rx-rbac-label"]),
                    tree,
                    classes=["is-card", "rx-rbac-editor"],
                    id="rbac-role-editor",
                )
            )
    if rows:
        body.append(h.frame(*rows, classes=["rx-rbac-role-list"], id="rbac-role-list"))
    else:
        body.append(h.text("尚无角色", variant="muted"))
    return body

def _users_tab(ctx: Context) -> list[Accrete]:
    snapshot = POLICY.refresh()
    src = POLICY.source
    if src is None or snapshot is None:
        return [h.text("数据源未加载（等待 rbac.source 扩展）", variant="muted")]
    groups = _groups(src)
    if not groups:
        return [h.text("尚无组织", variant="muted")]

    roles_by_id = snapshot.roles
    group_roles = snapshot.group_roles
    root_children = _group_children(groups)
    entries: list[Accrete] = []
    counter = 0

    def role_label(role_id: str) -> str:
        role = roles_by_id.get(role_id)
        if role is None:
            return role_id
        return role.name or role.id

    def build_row(group: Any, parent_path: str) -> None:
        nonlocal counter
        counter += 1
        token = str(counter)
        row_path = f"{parent_path}/{token}" if parent_path else token

        assigned_ids = sorted(
            group_roles.get(group.id, frozenset()),
            key=lambda rid: (role_label(rid).lower(), rid),
        )
        available = sorted(
            (role for role in roles_by_id.values() if role.id not in set(assigned_ids)),
            key=lambda role: (role_label(role.id).lower(), role.id),
        )

        async def remove_role(
            value: Any, gid: str = group.id, ids: tuple[str, ...] = tuple(assigned_ids)
        ) -> None:
            if not _guard(ctx):
                return
            data = value if isinstance(value, dict) else {}
            try:
                index = int(data.get("index"))
            except (TypeError, ValueError):
                return
            if index < 0 or index >= len(ids):
                return
            role_id = ids[index]
            found = await _ready_source(ctx)
            if found is None:
                _note(ctx, "数据源未加载")
                return
            try:
                found.revoke_group_role(gid, role_id)
            except Exception as exc:  # noqa: BLE001
                _note(ctx, f"撤销失败：{exc}")
                return
            POLICY.refresh(force=True)
            _note(ctx, f"已为组织 {gid} 撤销角色 {role_label(role_id)}")
            ctx.go(PAGE)

        role_keys = {
            f"rbac-group-{token}-role-{role.id}": role for role in available
        }

        async def add_role(value: Any, gid: str = group.id) -> None:
            if not _guard(ctx):
                return
            key = value.get("role") if isinstance(value, dict) else value
            picked = role_keys.get(str(key))
            role_id = picked.id if picked is not None else key
            if not isinstance(role_id, str) or not role_id:
                return
            found = await _ready_source(ctx)
            if found is None:
                _note(ctx, "数据源未加载")
                return
            try:
                found.assign_group_role(gid, role_id)
            except Exception as exc:  # noqa: BLE001
                _note(ctx, f"添加失败：{exc}")
                return
            POLICY.refresh(force=True)
            _note(ctx, f"已为组织 {gid} 添加角色 {role_label(role_id)}")
            ctx.go(PAGE)

        chips: list[Accrete] = [
            h.chips(role_label(rid), role="removable", classes=["rx-rbac-role-chip"])
            for rid in assigned_ids
        ]
        picker = (
            h.loom(
                h.picker(
                    tag="role",
                    expand=True,
                    children=[
                        h.text(role_label(role.id), id=key)
                        for key, role in role_keys.items()
                    ],
                    classes=["rx-rbac-role-picker"],
                    id=f"rbac-group-add-{token}",
                ),
                submit=["change"],
                id=f"rbac-group-add-loom-{token}",
                dest={'value': lambda value, gid=group.id: add_role(value, gid)},
            )
            if available
            else None
        )
        shape = {
            "type": "loom",
            "id": f"rbac-group-roles-{token}",
            "attrs": {"class": ["chips", "round", "rx-rbac-role-loom"]},
            "children": [*chips, *([picker] if picker is not None else [])],
            "dest": {"remove": {"__landing__": remove_role, "__auth__": False}},
        }
        entries.append(
            h.entry(
                h.frame(
                    h.text(group.name or group.id, classes=["rx-rbac-org-name"]),
                    shape,
                    horizontal=True,
                    classes=["rx-rbac-org-row"],
                ),
                id=row_path,
                classes=["rx-rbac-org-entry"],
            )
        )
        for child in root_children.get(group.id, ()):
            build_row(child, row_path)

    for root in root_children.get(None, ()):
        build_row(root, "")
    return [
        h.text("组织", classes=["rx-rbac-section-title"]),
        h.tiles(
            *entries,
            tree=True,
            indent="1.1rem",
            classes=["rx-rbac-org-tree"],
            id="rbac-org-tree",
        ),
    ]
