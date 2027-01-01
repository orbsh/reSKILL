#!/usr/bin/env python3
"""Skill RBAC gate — `/skill-rbac` tabs, compact role form, grant editor and org chips in Chromium.

    python3 tools/gate_skill_rbac.py

Exit code 0 = gate passed.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from reflux.testing.cdp import console_errors, open_page, report  # noqa: E402

from reskill.app import build_app  # noqa: E402
from reskill.core.config import settings as core_settings  # noqa: E402
from reskill.extensions.rbac_sql.store import RbacSqliteStore  # noqa: E402
from reskill.skills.rbac import Group  # noqa: E402

PAGE = "/skill-rbac"
NOISE = "viewBox: Unexpected end of attribute"


def wait_for(predicate, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def type_into(cdp, selector: str, value: str) -> None:
    cdp.eval(
        "(() => { const el = document.querySelector(" + repr(selector) + ");"
        " if (!el) return false; el.focus(); el.value = " + repr(value) + ";"
        " el.dispatchEvent(new Event('input', {bubbles: true}));"
        " el.dispatchEvent(new Event('change', {bubbles: true})); return true; })()"
    )


def click_text(cdp, scope: str, text: str) -> bool:
    return bool(
        cdp.eval(
            "(() => { const root = document.querySelector(" + repr(scope) + ");"
            " if (!root) return false; const hit = [...root.querySelectorAll('button')]"
            ".find(b => (b.innerText || '').trim() === " + repr(text) + ");"
            " if (!hit) return false; hit.click(); return true; })()"
        )
    )


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            skills = Path(where) / "skills"
            (skills / "frontend" / "react").mkdir(parents=True)
            (skills / "frontend" / "react" / "SKILL.md").write_text(
                "---\ndescription: React hooks\n---\n# react\n", encoding="utf-8"
            )
            (skills / "frontend" / "vue").mkdir(parents=True)
            (skills / "frontend" / "vue" / "SKILL.md").write_text(
                "---\ndescription: Vue components\n---\n# vue\n", encoding="utf-8"
            )
            repo = str((Path(where) / ".reskill" / "rbac.sqlite3").resolve())
            core_settings.auth.mode = "dev"
            settings = core_settings.model_copy(deep=True)
            settings.extensions.enabled = ["auth", "layout", "skills_tree", "skill_rbac", "rbac_sql"]
            settings.extension = dict(settings.extension or {})
            settings.extension["auth"] = {"mode": "dev"}
            settings.extension["skill_rbac"] = {"admin_users": ["local-user"], "ttl": 0.0}
            settings.extension["rbac_sql"] = {"path": repo}
            settings.extension["skills_tree"] = {
                "paths": [str(skills)],
                "index_path": str(Path(where) / "skills-index.sqlite3"),
            }
            app = build_app(settings=settings)
            store = RbacSqliteStore(repo)
            store.ensure_schema()
            store.create_role("dev", "开发角色")
            store.set_role_skills("dev", {"frontend/react"})
            store.create_role("ops", "运维")
            store.add_group(Group(id="root", name="总部"))
            store.add_group(Group(id="team", parent="root", name="研发"))
            store.assign_group_role("team", "dev")

            with open_page(app=app, path=PAGE, settle=0.8) as (cdp, _base):
                users_drawn = wait_for(lambda: "研发" in (cdp.eval("document.body.innerText") or ""))
                text = cdp.eval("document.body.innerText") or ""
                active = cdp.eval(
                    "(() => { const el = document.querySelector('#rbac-tabs .rx-rbac-tab.is-active');"
                    " return el ? (el.innerText || '').trim() : null; })()"
                )
                checks.append(
                    (
                        "the users tab is first and is the default tab",
                        bool(users_drawn)
                        and active == "用户"
                        and "用户" in text
                        and "角色" in text
                        and "开发角色" not in text
                        and "技能权限（RBAC）" not in text
                        and "重载" not in text,
                        str({"active": active, "text": text[:100]}),
                    )
                )
                click_text(cdp, "#rbac-tabs", "角色")
                drawn = wait_for(lambda: "开发角色" in (cdp.eval("document.body.innerText") or ""))
                text = cdp.eval("document.body.innerText") or ""
                checks.append(
                    (
                        "the role tab draws the role list with two tabs and no big title",
                        bool(drawn)
                        and "角色" in text
                        and "用户" in text
                        and "开发角色" in text
                        and "技能权限（RBAC）" not in text
                        and "重载" not in text,
                        text[:120],
                    )
                )

                layout = cdp.eval(
                    "(() => { const rail = document.getElementById('rbac-tabs');"
                    " const content = document.getElementById('rbac-content');"
                    " const tab = rail && rail.querySelector('.rx-rbac-tab');"
                    " const row = document.querySelector('.rx-rbac-role-row');"
                    " if (!rail || !content || !tab) return null;"
                    " const rr = rail.getBoundingClientRect(), cs = getComputedStyle(content);"
                    " return {railWidth: Math.round(rr.width), railDir: getComputedStyle(rail).flexDirection,"
                    " railPos: getComputedStyle(rail).position, writing: getComputedStyle(tab).writingMode,"
                    " contentClass: content.className, contentDir: cs.flexDirection,"
                    " contentOverflow: cs.overflowY, contentJustify: cs.justifyContent,"
                    " contentHeight: Math.round(content.getBoundingClientRect().height),"
                    " viewHeight: window.innerHeight,"
                    " rowJustify: row ? getComputedStyle(row).justifyContent : null,"
                    " rowHeight: row ? Math.round(row.getBoundingClientRect().height) : null,"
                    " fieldsInline: (() => { const info = row && row.querySelector('.rx-rbac-role-info');"
                    " return info ? getComputedStyle(info).flexDirection : null; })()}; })()"
                ) or {}
                checks.append(
                    (
                        "tabs are a fixed 1em vertical-text left rail and the content is a top-down scroll frame",
                        int(layout.get("railWidth", 0)) in (15, 16, 17)
                        and layout.get("railDir") == "column"
                        and layout.get("railPos") in ("sticky", "fixed")
                        and layout.get("writing", "").startswith("vertical")
                        and "scrolly" in str(layout.get("contentClass", ""))
                        and layout.get("contentDir") == "column"
                        and layout.get("contentOverflow") in ("auto", "scroll")
                        and layout.get("contentJustify") in ("flex-start", "flow-start")
                        and int(layout.get("contentHeight", 0)) > 100
                        and int(layout.get("contentHeight", 0)) <= int(layout.get("viewHeight", 0)) + 2
                        and layout.get("rowJustify") in ("flex-start", "flow-start")
                        and 0 < int(layout.get("rowHeight", 0) or 0) <= 36
                        and layout.get("fieldsInline") == "row",
                        str(layout),
                    )
                )

                # + swaps itself for one inline capsule (loom) holding two compact field shells.
                plus_before = bool(
                    cdp.eval("!!document.querySelector('#rbac-role-create-plus button')")
                )
                cdp.click_js("document.querySelector('#rbac-role-create-plus button')")
                opened = wait_for(
                    lambda: cdp.eval(
                        "!!document.getElementById('rbac-role-create-form')"
                        " && !document.querySelector('#rbac-role-create-plus')"
                    )
                )
                capsule = cdp.eval(
                    "(() => { const form = document.getElementById('rbac-role-create-form');"
                    " if (!form) return null; const cs = getComputedStyle(form);"
                    " const fields = [...form.querySelectorAll('.rx-rbac-field')].map(f => {"
                    " const head = f.querySelector(':scope > .frame-head');"
                    " const input = f.querySelector('input');"
                    " if (!head || !input) return null;"
                    " const fr = f.getBoundingClientRect(), hr = head.getBoundingClientRect();"
                    " return {label: (head.innerText || '').trim(), placeholder: input.getAttribute('placeholder') || '',"
                    " pos: getComputedStyle(head).position, delta: Math.abs((hr.top + hr.bottom) / 2 - fr.top),"
                    " bg: getComputedStyle(head).backgroundColor}; });"
                    " return {cls: form.className, dir: cs.flexDirection, radius: cs.borderTopLeftRadius,"
                    " border: cs.borderTopWidth, popover: !!document.querySelector('#rbac-role-create-popover'),"
                    " cancel: !!form.querySelector('.rx-rbac-role-cancel button'),"
                    " count: document.querySelectorAll('#rbac-role-create-form').length, fields}; })()"
                ) or {}
                fields = capsule.get("fields") or []
                checks.append(
                    (
                        "+ creates one inline capsule with two field shells and removes the +",
                        plus_before
                        and bool(opened)
                        and capsule.get("count") == 1
                        and "rx-rbac-role-creator" in str(capsule.get("cls", ""))
                        and capsule.get("dir") == "row"
                        and str(capsule.get("radius", "")).startswith("999")
                        and capsule.get("border") == "1px"
                        and capsule.get("popover") is False
                        and capsule.get("cancel") is True
                        and len(fields) == 2
                        and [f["label"] for f in fields] == ["角色名", "描述"]
                        and all(f["pos"] == "absolute" and f["delta"] <= 2.0 for f in fields)
                        and [f["placeholder"] for f in fields] == ["例如：管理员", "可选，例如：可以查看全部技能"],
                        str(capsule),
                    )
                )

                type_into(cdp, "#rbac-role-create-name input", "qa")
                type_into(cdp, "#rbac-role-create-description input", "质量保障")
                click_text(cdp, "#rbac-role-create-form", "创建")
                created = wait_for(
                    lambda: "质量保障" in (cdp.eval("document.body.innerText") or "")
                    and not cdp.eval("!!document.getElementById('rbac-role-create-form')")
                    and cdp.eval("!!document.querySelector('#rbac-role-create-plus button')")
                )
                snap = store.snapshot()
                checks.append(
                    (
                        "creating a role stores its optional description and brings the + back",
                        bool(created) and "qa" in snap.roles and snap.roles["qa"].description == "质量保障",
                        str({k: (r.name, r.description) for k, r in snap.roles.items()}),
                    )
                )

                # Cancel closes the capsule without creating anything and restores the +.
                cdp.click_js("document.querySelector('#rbac-role-create-plus button')")
                wait_for(lambda: bool(cdp.eval("!!document.getElementById('rbac-role-create-form')")))
                cdp.click_js("document.querySelector('#rbac-role-create-cancel button')")
                cancelled = wait_for(
                    lambda: bool(cdp.eval("!document.getElementById('rbac-role-create-form')"
                        " && !!document.querySelector('#rbac-role-create-plus button')"))
                )
                checks.append(
                    (
                        "cancelling the create capsule restores the + without creating a role",
                        bool(cancelled) and set(store.snapshot().roles) == {"dev", "ops", "qa"},
                        str(sorted(store.snapshot().roles)),
                    )
                )

                # Clicking the title opens the grant editor with the same compact fields and the skill tree.
                cdp.click_js("document.getElementById('rbac-role-toggle-qa')")
                editing = wait_for(
                    lambda: bool(cdp.eval("!!document.getElementById('rbac-role-editor')"))
                )
                editor = cdp.eval(
                    "(() => { const ed = document.getElementById('rbac-role-editor');"
                    " if (!ed) return null; return {fields: ed.querySelectorAll('.rx-rbac-field').length,"
                    " tree: !!ed.querySelector('#rbac-role-tree-qa'), rows: ed.querySelectorAll('.tree-row').length}; })()"
                ) or {}
                checks.append(
                    (
                        "editing a role opens the compact fields and its skill-grant tree",
                        bool(editing) and editor.get("fields") == 2
                        and bool(editor.get("tree")) and int(editor.get("rows", 0)) >= 1,
                        str(editor),
                    )
                )
                hierarchy = cdp.eval(
                    "(() => { const rows = [...document.querySelectorAll('#rbac-role-tree-qa .tree-row')];"
                    " return rows.map(r => ({path: r.getAttribute('data-tree-path'), level: r.getAttribute('aria-level')})); })()"
                ) or []
                checks.append(
                    (
                        "the grant tree uses provider directory rows (skills / frontend / react, vue)",
                        [row.get("path") for row in hierarchy]
                        == [
                            "skills",
                            "skills/frontend",
                            "skills/frontend/react",
                            "skills/frontend/vue",
                        ]
                        and [row.get("level") for row in hierarchy] == ["1", "2", "3", "3"],
                        str(hierarchy),
                    )
                )
                tree_look = cdp.eval(
                    "(() => { const tree = document.querySelector('#rbac-role-tree-qa');"
                    " const indent = tree.querySelector('.tree-indent');"
                    " const twisty = tree.querySelector('button.tree-twisty');"
                    " const mark = twisty && twisty.querySelector('svg.tree-twisty-mark');"
                    " return {guides: tree.querySelectorAll('.tree-indent.tree-guides').length,"
                    " indentBg: indent ? getComputedStyle(indent).backgroundImage : null,"
                    " twistySvg: !!mark, twistyText: twisty ? (twisty.innerText || '').trim() : null,"
                    " expanded: twisty ? twisty.getAttribute('aria-expanded') : null,"
                    " fill: mark ? getComputedStyle(mark).fill : null}; })()"
                ) or {}
                checks.append(
                    (
                        "the tree drops guide lines and uses the rounded grey triangle twisty",
                        tree_look.get("guides") == 0
                        and tree_look.get("indentBg") == "none"
                        and bool(tree_look.get("twistySvg"))
                        and tree_look.get("twistyText") == ""
                        and tree_look.get("expanded") == "true",
                        str(tree_look),
                    )
                )
                cdp.eval(
                    "(() => { const box = document.querySelector('#rbac-role-tree-qa .tree-row[data-tree-path=\"skills/frontend/react\"] input.tree-check');"
                    " if (box) box.click(); })()"
                )
                checked_saved = wait_for(
                    lambda: "frontend/react" in set(store.snapshot().roles["qa"].allow)
                )
                partial = cdp.eval(
                    "(() => { const box = document.querySelector('#rbac-role-tree-qa .tree-row[data-tree-path=\"skills/frontend\"] input.tree-check');"
                    " if (!box) return null; const s = getComputedStyle(box, '::before');"
                    " return {indeterminate: box.indeterminate, checked: box.checked,"
                    " w: s.width, h: s.height, clip: s.clipPath}; })()"
                ) or {}
                dash = (
                    partial.get("indeterminate") is True
                    and partial.get("checked") is False
                    and partial.get("clip") == "none"
                    and float((partial.get("w") or "0px").replace("px", ""))
                    > float((partial.get("h") or "0px").replace("px", "")) * 2
                )
                checks.append(
                    (
                        "checking a grant tree leaf saves immediately and leaves a dash on the partial parent",
                        bool(checked_saved) and bool(dash),
                        str({"saved": sorted(store.snapshot().roles["qa"].allow), "parent": partial}),
                    )
                )

                # Delete asks in the row, then removes the row.
                click_text(cdp, "#rbac-role-qa", "删除")
                confirming = wait_for(lambda: "删除角色？" in (cdp.eval("document.body.innerText") or ""))
                cdp.click_js("document.getElementById('rbac-role-delete-confirm-qa')")
                deleted = wait_for(
                    lambda: bool(cdp.eval("!document.querySelector('#rbac-role-qa')"))
                )
                checks.append(
                    (
                        "deleting a role confirms in the row and removes it",
                        bool(confirming and deleted) and "qa" not in store.snapshot().roles,
                        "",
                    )
                )

                # Users tab: org tree, removable role chips in a shaped loom, trailing + chooser.
                click_text(cdp, "#rbac-tabs", "用户")
                users = wait_for(lambda: "研发" in (cdp.eval("document.body.innerText") or ""))
                org = cdp.eval(
                    "(() => { const tree = document.getElementById('rbac-org-tree');"
                    " if (!tree) return null; const chip = tree.querySelector('.rx-rbac-role-chip .chip');"
                    " const loom = tree.querySelector('.rx-rbac-role-loom');"
                    " const remove = tree.querySelector('.rx-rbac-role-loom .loom-remove');"
                    " const shell = loom ? getComputedStyle(loom) : null;"
                    " const inner = tree.querySelector('.rx-rbac-role-chip');"
                    " const innerStyle = inner ? getComputedStyle(inner) : null;"
                    " return {rows: tree.querySelectorAll('.tree-row').length,"
                    " text: tree.innerText, chip: chip ? chip.innerText.trim() : null,"
                    " box: shell ? shell.borderTopWidth : null,"
                    " pad: shell ? shell.paddingTop : null,"
                    " gap: shell ? shell.gap : null,"
                    " innerBorder: innerStyle ? innerStyle.borderTopWidth : null,"
                    " innerBg: innerStyle ? innerStyle.backgroundColor : null,"
                    " innerRadius: innerStyle ? innerStyle.borderTopLeftRadius : null,"
                    " chips: loom ? loom.classList.contains('chips') : false,"
                    " round: loom ? loom.classList.contains('round') : false,"
                    " remove: !!remove}; })()"
                ) or {}
                checks.append(
                    (
                        "the users tab draws the org tree with removable role chips in a shaped loom",
                        bool(users) and int(org.get("rows", 0)) >= 2
                        and "总部" in str(org.get("text")) and "研发" in str(org.get("text"))
                        and org.get("chip") == "dev" and org.get("chips") and org.get("round")
                        and org.get("box") not in (None, "0px")
                        and org.get("pad") == "2px" and org.get("gap") == "2px"
                        and org.get("innerBorder") == "0px"
                        and org.get("innerBg") not in (None, "rgba(0, 0, 0, 0)")
                        and org.get("innerRadius") not in (None, "0px")
                        and bool(org.get("remove")),
                        str(org),
                    )
                )

                # Click the chip's ×; the role leaves the group.
                cdp.click_js("document.querySelector('#rbac-org-tree .rx-rbac-role-loom .loom-remove')")
                removed = wait_for(
                    lambda: store.snapshot().group_roles.get("team", frozenset()) == frozenset()
                )
                checks.append(("clicking a chip × revokes the group role", bool(removed), ""))

                # Open the root row's + chooser and pick dev.
                cdp.eval(
                    "(() => { const rows = [...document.querySelectorAll('#rbac-org-tree .tree-row')];"
                    " const root = rows.find(r => (r.innerText || '').includes('总部'));"
                    " const plus = root && root.querySelector('.rx-rbac-role-picker .picker-trigger');"
                    " if (plus) plus.click(); })()"
                )
                menu_open = wait_for(
                    lambda: cdp.eval(
                        "!!document.querySelector('#rbac-org-tree .picker-menu .picker-row')"
                    )
                )
                menu_style = cdp.eval(
                    "(() => { const opt = [...document.querySelectorAll('#rbac-org-tree .picker-row')]"
                    ".find(b => (b.innerText || '').trim() === 'dev'); if (!opt) return null;"
                    " const s = getComputedStyle(opt);"
                    " return {tag: opt.tagName, border: s.borderTopWidth, shadow: s.boxShadow,"
                    " bg: s.backgroundColor, radius: s.borderTopLeftRadius}; })()"
                ) or {}
                flat = (
                    menu_style.get("tag") == "DIV"
                    and menu_style.get("border") == "0px"
                    and menu_style.get("shadow") == "none"
                    and menu_style.get("bg") in ("rgba(0, 0, 0, 0)", "transparent")
                    and menu_style.get("radius") not in (None, "0px")
                )
                checks.append(
                    (
                        "the role chooser is a picker whose rows are flat DIV rows",
                        bool(flat),
                        str(menu_style),
                    )
                )
                picked = cdp.eval(
                    "(() => { const opt = [...document.querySelectorAll('#rbac-org-tree .picker-row')]"
                    ".find(b => (b.innerText || '').trim() === 'dev'); if (!opt) return false; opt.click(); return true; })()"
                )
                added = wait_for(
                    lambda: "dev" in store.snapshot().group_roles.get("root", frozenset())
                )
                checks.append(
                    (
                        "the org row + opens a role chooser and assigns the chosen role",
                        bool(menu_open and picked and added),
                        str(store.snapshot().group_roles),
                    )
                )

                errors = [e for e in console_errors(cdp) if NOISE not in e]
                checks.append(("no console errors", not errors, str(errors[:3])))
        finally:
            os.chdir(home)
    return report(checks, gate="skill_rbac")


if __name__ == "__main__":
    raise SystemExit(main())
