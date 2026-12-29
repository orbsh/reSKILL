#!/usr/bin/env python3
"""Jobs gate — `/jobs` toolbar, tree rows, rank/tag controls and the detail drawer in Chromium.

    python3 tools/gate_jobs.py
"""

from __future__ import annotations

import asyncio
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
from reskill.extensions.jobs.store import SQLiteJobStore  # noqa: E402


def wait_for(predicate, timeout: float = 6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            core_settings.auth.mode = "dev"
            settings = core_settings.model_copy(deep=True)
            settings.extensions.enabled = ["auth", "layout", "chat", "channel", "skills_tree", "jobs"]
            settings.extension = dict(settings.extension or {})
            settings.extension["auth"] = {"mode": "dev"}
            database = str((Path(where) / ".reskill/jobs.sqlite3").resolve())
            settings.extension["jobs"] = {"database": database, "poll_interval": 0.05}
            app = build_app(settings=settings)
            runner = sys.modules.get("reflux_ext_jobs.runner")
            if runner is not None:
                async def fake(job, hooks):
                    await asyncio.sleep(5)
                    return f"done:{job.title}"
                runner.run_agent_job = fake

            seeded = SQLiteJobStore(database)
            done = seeded.enqueue("已完成任务", "做完了", owner="local-user", importance=3)
            claimed = seeded.claim()
            assert claimed is not None
            seeded.complete(claimed.id, "完成了")
            failed = seeded.enqueue("失败任务", "出错", owner="local-user", max_attempts=1)
            claimed = seeded.claim()
            assert claimed is not None
            seeded.fail(claimed.id, "出错了")
            seeded.ensure_team("team-a", "Team A")
            seeded.add_team_member("team-a", "local-user")
            parent = seeded.enqueue("团队根任务", "团队指令", owner="local-user", scope_kind="team", scope_id="team-a")
            team_child = seeded.enqueue("团队子任务", "子指令", owner="local-user", scope_kind="team", scope_id="team-a", parent_id=parent.id)
            seeded.enqueue("团队孙任务", "孙指令", owner="local-user", scope_kind="team", scope_id="team-a", parent_id=team_child.id)
            personal_root = seeded.enqueue("个人根任务", "个人指令", owner="local-user")
            seeded.enqueue("个人子任务 A", "子指令 A", owner="local-user", parent_id=personal_root.id)
            personal_child = seeded.enqueue("个人子任务 B", "子指令 B", owner="local-user", parent_id=personal_root.id)
            seeded.enqueue("个人孙任务", "孙指令", owner="local-user", parent_id=personal_child.id)
            tree = seeded.tag_tree_create("team", "team-a", "状态")
            root_tag = seeded.tag_node_add(tree.id, "待办")
            seeded.tag_node_add(tree.id, "进行中", root_tag.id)
            seeded.set_task_tag(parent.id, "local-user", root_tag.id)
            seeded.close()

            with open_page(app=app, path="/jobs", settle=0.8) as (cdp, _base):
                drawn = wait_for(lambda: "已完成任务" in (cdp.eval("document.body.innerText") or ""))
                checks.append(("the jobs page draws the task index", bool(drawn), ""))
                text = cdp.eval("document.body.innerText") or ""
                checks.append(
                    (
                        "there is no big 任务树 heading",
                        "任务树" not in text,
                        "",
                    )
                )
                checks.append(
                    (
                        "seeded personal and team tasks show in the tree",
                        "已完成任务" in text and "失败任务" in text
                        and "团队根任务" in text and "团队子任务" in text
                        and "个人根任务" in text and "个人子任务 A" in text
                        and "个人孙任务" in text and "团队孙任务" in text,
                        "",
                    )
                )
                toolbar = cdp.eval(
                    "!!document.getElementById('jobs-toolbar') && !!document.querySelector('#job-add button')"
                )
                checks.append(("the toolbar has a leading + button", bool(toolbar), ""))
                float_state = cdp.eval(
                    "(() => { const bar = document.getElementById('jobs-toolbar');"
                    " const tree = document.getElementById('jobs-tree');"
                    " if (!bar || !tree) return null;"
                    " const b = bar.getBoundingClientRect(), t = tree.getBoundingClientRect();"
                    " return {position: getComputedStyle(bar).position, barBottom: Math.round(b.bottom), treeTop: Math.round(t.top),"
                    " text: document.body.innerText}; })()"
                ) or {}
                checks.append(
                    (
                        "the toolbar floats and the list clears it",
                        float_state.get("position") in ("sticky", "fixed")
                        and int(float_state.get("treeTop", 0)) >= int(float_state.get("barBottom", 0)),
                        str({k: float_state.get(k) for k in ("position", "barBottom", "treeTop")}),
                    )
                )
                checks.append(
                    (
                        "personal and team tasks share one list with distinct scope marks",
                        "个人任务" not in str(float_state.get("text", ""))
                        and "团队任务 · team-a" not in str(float_state.get("text", ""))
                        and (cdp.eval("document.querySelectorAll('.rx-task-scope-user').length") or 0) >= 2
                        and (cdp.eval("document.querySelectorAll('.rx-task-scope-team').length") or 0) >= 2,
                        "",
                    )
                )
                tree_state = cdp.eval(
                    """(() => {
                        const rows = [...document.querySelectorAll('#jobs-tree .tree-row')];
                        const widths = rows.map(r => {
                            const i = r.querySelector('.tree-indent');
                            return i ? Math.round(i.getBoundingClientRect().width) : null;
                        });
                        const guides = document.querySelectorAll('#jobs-tree .tree-indent.tree-guides').length;
                        const rowHeights = [...new Set(rows.map(r => Math.round(r.getBoundingClientRect().height)))];
                        return {count: rows.length, widths, guides, rowHeights};
                    })()"""
                ) or {}
                depths = sorted({w for w in tree_state.get("widths", []) if w is not None})
                checks.append(
                    (
                        "tree rows nest with indentation guides for subtasks",
                        int(tree_state.get("count", 0)) >= 8
                        and len(depths) >= 3
                        and int(depths[-1]) >= int(depths[0]) + 32
                        and int(tree_state.get("guides", 0)) >= 4,
                        str(tree_state),
                    )
                )

                status_marks = cdp.eval("document.querySelectorAll('.rx-task-status').length") or 0
                checks.append(("rows start with a status mark", status_marks >= 4, f"marks={status_marks}"))

                ranks = cdp.eval(
                    "({count: document.querySelectorAll('.rx-task-rank').length,"
                    " importance: document.querySelectorAll('.rx-task-rank-importance').length,"
                    " priority: document.querySelectorAll('.rx-task-rank-priority').length})"
                ) or {}
                checks.append(
                    (
                        "rows carry importance and priority rank fuses",
                        int(ranks.get("importance", 0)) >= 2 and int(ranks.get("priority", 0)) >= 2,
                        str(ranks),
                    )
                )
                rank_geom = cdp.eval(
                    "(() => { const row = document.querySelector('.rx-task-row-main');"
                    " if (!row) return null;"
                    " const t = row.querySelector('.rx-task-title').getBoundingClientRect();"
                    " const r = row.querySelector('.rx-task-ranks');"
                    " if (!r) return null;"
                    " const b = r.getBoundingClientRect();"
                    " return {gap: Math.round(b.left - t.right), dir: getComputedStyle(r).flexDirection,"
                    " sameLine: Math.abs((b.top + b.bottom) / 2 - (t.top + t.bottom) / 2) < 3}; })()"
                ) or {}
                checks.append(
                    (
                        "rank fuses sit immediately after the title on the same line",
                        0 <= int(rank_geom.get("gap", 99)) <= 14
                        and rank_geom.get("dir") == "row"
                        and bool(rank_geom.get("sameLine")),
                        str(rank_geom),
                    )
                )
                rank_metrics = cdp.eval(
                    """(() => {
                        const rank = document.querySelector('.rx-task-rank-importance');
                        const svg = rank && rank.querySelector('svg');
                        const b = rank && rank.querySelector('.notch b');
                        if (!svg || !b) return null;
                        const r = svg.getBoundingClientRect();
                        const cs = getComputedStyle(b);
                        return {w: Math.round(r.width), h: Math.round(r.height),
                                fontSize: cs.fontSize, fontWeight: cs.fontWeight,
                                starPath: (svg.querySelector('path')?.getAttribute('d') || '').slice(0, 24),
                                starColor: getComputedStyle(rank.querySelector('.notch')).color,
                                flameColor: getComputedStyle(document.querySelector('.rx-task-rank-priority .notch')).color};
                    })()"""
                ) or {}
                checks.append(
                    (
                        "rank marks use skiff's 13px glyph and 8px value",
                        rank_metrics.get("w") == 13 and rank_metrics.get("h") == 13
                        and rank_metrics.get("fontSize") == "8px"
                        and str(rank_metrics.get("starPath", "")).startswith("M11.525 2.295"),
                        str(rank_metrics),
                    )
                )

                tag_state = cdp.eval(
                    """(() => {
                        const segs = [...document.querySelectorAll('.rx-task-tags .tag-seg')].map(x => x.innerText);
                        const clear = document.querySelector('.rx-task-tags .tag-clear');
                        return {segs, marks: document.querySelectorAll('.rx-task-tags .tag-mark').length,
                                clearOpacity: clear ? getComputedStyle(clear).opacity : null};
                    })()"""
                ) or {}
                checks.append(
                    (
                        "the row tag component shows connected segments with drawn marks",
                        "待办" in tag_state.get("segs", [])
                        and int(tag_state.get("marks", 0)) >= 2
                        and str(tag_state.get("clearOpacity")) == "0",
                        str(tag_state),
                    )
                )

                # tag cascade: click + -> roots -> click root -> children -> click child -> path updates
                cdp.click_js("document.querySelector('.rx-task-tags .tag-add')")
                menu_open = wait_for(
                    lambda: cdp.eval(
                        "(() => { const p = document.querySelector('.tag-pop');"
                        " return !!p && p.matches(':popover-open'); })()"
                    )
                    is True
                )
                checks.append(("clicking the tag + opens the top-layer menu", bool(menu_open), ""))
                root_seen = wait_for(
                    lambda: "待办" in (cdp.eval("[...document.querySelectorAll('.tag-option')].map(x => x.innerText).join(' ')" ) or "")
                )
                checks.append(("the producer answers with the root option level", bool(root_seen), ""))
                cdp.click_js(
                    "[...document.querySelectorAll('.tag-option')].find(x => x.innerText.trim() === '待办')"
                )
                child_seen = wait_for(
                    lambda: "进行中" in (cdp.eval("[...document.querySelectorAll('.tag-option')].map(x => x.innerText).join(' ')" ) or "")
                )
                checks.append(("the producer answers with the next option level", bool(child_seen), ""))
                cdp.click_js(
                    "[...document.querySelectorAll('.tag-option')].find(x => x.innerText.trim() === '进行中')"
                )
                segments_updated = wait_for(
                    lambda: cdp.eval("[...document.querySelectorAll('.rx-task-tags .tag-seg')].map(x => x.innerText).includes('进行中')")
                    is True
                )
                checks.append(("selecting a leaf updates the path capsule", bool(segments_updated), ""))
                wait_for(lambda: cdp.eval("!document.querySelector('.tag-pop')") is True)
                if cdp.eval("!!document.querySelector('.tag-scrim')") is True:
                    cdp.click_js("document.querySelector('.tag-scrim')")
                wait_for(lambda: cdp.eval("!document.querySelector('.tag-scrim')") is True)

                before = cdp.eval(
                    "(() => { const b = [...document.querySelectorAll('button')]"
                    ".find(x => x.textContent.trim() === '团队根任务');"
                    " const row = b && b.closest('.tree-row');"
                    " const scope = document.getElementById('jobs-tree');"
                    " return row && scope ? {row: row.getBoundingClientRect().width,"
                    " scope: scope.getBoundingClientRect().width} : null; })()"
                )
                cdp.click_js(
                    "[...document.querySelectorAll('button')]"
                    ".find(x => x.textContent.trim() === '团队根任务')"
                )
                opened = wait_for(lambda: cdp.eval("!!document.querySelector('.rx-task-drawer')") is True)
                checks.append(("clicking a title opens the detail drawer", bool(opened), ""))
                wait_for(
                    lambda: cdp.eval(
                        "(() => { const d = document.querySelector('.rx-task-drawer');"
                        " return !!d && Math.abs(d.getBoundingClientRect().right - innerWidth) <= 1; })()"
                    )
                    is True
                )
                drawer = cdp.eval(
                    "(() => { const d = document.querySelector('.rx-task-drawer'); if (!d) return null;"
                    " const r = d.getBoundingClientRect(); const cs = getComputedStyle(d);"
                    " return {position: cs.position, text: d.innerText, animation: cs.animationName}; })()"
                ) or {}
                checks.append(
                    (
                        "the drawer is fixed and shows team policy and tag forest",
                        drawer.get("position") == "fixed"
                        and "任务分类策略" in str(drawer.get("text", ""))
                        and "标签森林" in str(drawer.get("text", "")),
                        str(drawer.get("position")),
                    )
                )
                head_geom = cdp.eval(
                    "(() => { const d = document.querySelector('.rx-task-drawer');"
                    " const h = d?.querySelector(':scope > .rx-task-drawer-head');"
                    " return {head: h ? Math.round(h.getBoundingClientRect().height) : null,"
                    " body: !!d?.querySelector(':scope > .rx-task-drawer-body'),"
                    " scrim: !!document.querySelector('.rx-task-drawer-scrim')}; })()"
                ) or {}
                checks.append(
                    (
                        "drawer sections are content-sized with a body scroller and outside scrim",
                        head_geom.get("head") is not None
                        and int(head_geom.get("head", 999)) < 80
                        and bool(head_geom.get("body"))
                        and bool(head_geom.get("scrim")),
                        str(head_geom),
                    )
                )
                after = cdp.eval(
                    "(() => { const b = [...document.querySelectorAll('button')]"
                    ".find(x => x.textContent.trim() === '团队根任务');"
                    " const row = b && b.closest('.tree-row');"
                    " const scope = document.getElementById('jobs-tree');"
                    " return row && scope ? {row: row.getBoundingClientRect().width,"
                    " scope: scope.getBoundingClientRect().width} : null; })()"
                )
                same = (
                    before is not None and after is not None
                    and abs(float(before["row"]) - float(after["row"])) < 0.5
                    and abs(float(before["scope"]) - float(after["scope"])) < 0.5
                )
                checks.append(("opening the drawer leaves the index geometry unchanged", bool(same), f"before={before} after={after}"))
                if cdp.eval("!!document.querySelector('.rx-task-drawer-close')") is True:
                    cdp.click_js("document.querySelector('.rx-task-drawer-close')")
                closed = wait_for(lambda: cdp.eval("!document.querySelector('.rx-task-drawer')") is True)
                checks.append(("the drawer closes without redrawing the index", bool(closed), ""))
                cdp.click_js(
                    "[...document.querySelectorAll('button')]"
                    ".find(x => x.textContent.trim() === '团队根任务')"
                )
                wait_for(
                    lambda: cdp.eval(
                        "(() => { const d = document.querySelector('.rx-task-drawer');"
                        " return !!d && Math.abs(d.getBoundingClientRect().right - innerWidth) <= 1; })()"
                    )
                    is True
                )
                time.sleep(0.25)
                cdp.click_js("document.querySelector('.rx-task-drawer-scrim')")
                outside_closed = wait_for(lambda: cdp.eval("!document.querySelector('.rx-task-drawer')") is True)
                checks.append(("clicking outside the drawer closes it", bool(outside_closed), ""))

                # + opens the new-task drawer with the title/prompt form
                cdp.click_js("document.querySelector('#job-add button')")
                has_form = wait_for(
                    lambda: cdp.eval(
                        "!!(document.getElementById('job-create') && document.querySelector('#job-create input')"
                        " && document.querySelector('#job-create textarea'))"
                    )
                    is True
                )
                checks.append(("+ opens the new task form", bool(has_form), ""))
                wait_for(
                    lambda: cdp.eval(
                        "(() => { const d = document.querySelector('.rx-task-drawer');"
                        " return !!d && Math.abs(d.getBoundingClientRect().right - innerWidth) <= 1; })()"
                    )
                    is True
                )
                cdp.eval(
                    "(() => {"
                    " const input = document.querySelector('#job-create input');"
                    " const area = document.querySelector('#job-create textarea');"
                    " input.value = '新任务'; input.dispatchEvent(new Event('input', {bubbles: true}));"
                    " area.value = '请执行'; area.dispatchEvent(new Event('input', {bubbles: true}));"
                    " return true;"
                    "})()"
                )
                cdp.click_js(
                    "[...document.querySelectorAll('#job-create button')]"
                    ".find(b => b.textContent.trim() === '创建任务')"
                )
                landed = wait_for(
                    lambda: cdp.eval(
                        "[...document.querySelectorAll('#jobs-tree button')]"
                        ".some(b => b.textContent.trim() === '新任务')"
                    )
                    is True
                )
                checks.append(("creating a job shows it in the index", bool(landed), ""))
                # Embedded task conversation: opening detail shows no chat; the action opens the
                # same stream/composer inside the drawer without leaving /jobs.
                cdp.click_js(
                    "[...document.querySelectorAll('#jobs-tree button')]"
                    ".find(x => x.textContent.trim() === '新任务')"
                )
                detail_open = wait_for(
                    lambda: cdp.eval(
                        "!!document.querySelector('.rx-task-drawer') && !document.querySelector('.rx-job-chat-window')"
                    )
                    is True
                )
                placeholder = cdp.eval(
                    "(() => { const p = document.querySelector('.rx-job-chat-placeholder');"
                    " if (!p) return null; const cs = getComputedStyle(p);"
                    " const wm = p.querySelector('.rx-job-chat-watermark');"
                    " const r = p.getBoundingClientRect();"
                    " return {border: cs.borderTopStyle, w: Math.round(r.width), h: Math.round(r.height),"
                    " group: !!p.querySelector('.rx-job-chat-watermark-group'),"
                    " plus: !!p.querySelector('.rx-job-chat-watermark-plus'),"
                    " opacity: wm ? getComputedStyle(wm).opacity : null}; })()"
                ) or {}
                checks.append(
                    (
                        "task detail starts with a dashed 2:1 watermark chat placeholder",
                        bool(detail_open)
                        and placeholder.get("border") == "dashed"
                        and bool(placeholder.get("group"))
                        and bool(placeholder.get("plus"))
                        and float(placeholder.get("opacity") or 1) <= 0.2
                        and abs(float(placeholder.get("w", 0)) / 2 - float(placeholder.get("h", 0))) <= 2,
                        str(placeholder),
                    )
                )
                if placeholder:
                    wait_for(
                        lambda: cdp.eval(
                            "(() => { const d = document.querySelector('.rx-task-drawer');"
                            " return !!d && Math.abs(d.getBoundingClientRect().right - innerWidth) <= 1; })()"
                        )
                        is True
                    )
                    time.sleep(0.25)
                    cdp.click_js("document.querySelector('.rx-job-chat-placeholder')")
                chat_open = wait_for(
                    lambda: cdp.eval(
                        "!!document.querySelector('.rx-task-drawer .rx-job-chat-window')"
                        " && !!document.querySelector('.rx-job-chat-window #messages')"
                        " && !!document.querySelector('.rx-job-chat-window #composer-row textarea')"
                        " && !!document.getElementById('jobs-tree')"
                    )
                    is True
                )
                checks.append(("the placeholder opens the stream window inside the drawer without navigating", bool(chat_open), ""))
                chat_geom = cdp.eval(
                    "(() => { const d = document.querySelector('.rx-task-drawer');"
                    " const b = d?.querySelector(':scope > .rx-task-drawer-body');"
                    " const host = d?.querySelector(':scope > .rx-job-chat-host');"
                    " const w = d?.querySelector('.rx-job-chat-window');"
                    " if (!d || !b || !host || !w) return null;"
                    " const dr = d.getBoundingClientRect(), br = b.getBoundingClientRect(),"
                    " hr = host.getBoundingClientRect(), wr = w.getBoundingClientRect();"
                    " return {drawerH: Math.round(dr.height), bodyH: Math.round(br.height),"
                    " hostH: Math.round(hr.height), winW: Math.round(wr.width), winH: Math.round(wr.height),"
                    " winBottom: Math.round(wr.bottom), drawerBottom: Math.round(dr.bottom),"
                    " border: getComputedStyle(w).borderTopStyle,"
                    " placeholder: !!d.querySelector('.rx-job-chat-placeholder'),"
                    " bodyScroll: b.scrollHeight <= b.clientHeight + 1 || getComputedStyle(b).overflowY === 'auto',"
                    " composer: !!w.querySelector('#composer-row textarea')}; })()"
                ) or {}
                checks.append(
                    (
                        "the opened conversation is full width, height half its width and solid-bordered",
                        chat_geom.get("winH") is not None
                        and int(chat_geom.get("winW", 0)) > 0
                        and abs(float(chat_geom.get("winW", 0)) / 2 - float(chat_geom.get("winH", 0))) <= 2
                        and int(chat_geom.get("winBottom", 9999)) <= int(chat_geom.get("drawerBottom", 0)) + 1
                        and chat_geom.get("border") == "solid"
                        and not bool(chat_geom.get("placeholder"))
                        and bool(chat_geom.get("composer")),
                        str(chat_geom),
                    )
                )
                resize_before = cdp.eval(
                    "(() => { const w = document.querySelector('.rx-job-chat-window');"
                    " const g = w?.querySelector(':scope > .frame-resize-handle.edge-top');"
                    " if (!w || !g) return null;"
                    " const wr = w.getBoundingClientRect(), gr = g.getBoundingClientRect();"
                    " return {h: wr.height, top: wr.top, bottom: wr.bottom,"
                    " x: gr.left + gr.width / 2, y: gr.top + gr.height / 2}; })()"
                )
                if resize_before:
                    x, y = float(resize_before["x"]), float(resize_before["y"])
                    cdp.call(
                        "Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
                        button="left", buttons=1, clickCount=1,
                    )
                    for i in range(1, 5):
                        cdp.call(
                            "Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y - 17.5 * i,
                            button="left", buttons=1,
                        )
                        time.sleep(0.03)
                    cdp.call(
                        "Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y - 70,
                        button="left", buttons=0, clickCount=1,
                    )
                    time.sleep(0.15)
                resize_after = cdp.eval(
                    "(() => { const w = document.querySelector('.rx-job-chat-window');"
                    " const g = w?.querySelector(':scope > .frame-resize-handle.edge-top');"
                    " if (!w || !g) return null;"
                    " const wr = w.getBoundingClientRect(), gr = g.getBoundingClientRect();"
                    " return {h: wr.height, top: wr.top, bottom: wr.bottom,"
                    " handleTop: gr.top, style: w.style.height}; })()"
                ) or {}
                resize_ok = (
                    resize_before is not None
                    and int(resize_after.get("h", 0)) >= int(resize_before["h"]) + 60
                    and abs(float(resize_after.get("bottom", 0)) - float(resize_before["bottom"])) <= 2
                    and float(resize_after.get("top", 9999)) <= float(resize_before["top"]) - 60
                    and abs(float(resize_after.get("handleTop", 0)) - float(resize_after.get("top", -99))) <= 1
                )
                checks.append(
                    (
                        "dragging the conversation top edge grows it upward with its bottom fixed",
                        bool(resize_ok),
                        f"before={resize_before} after={resize_after}",
                    )
                )
                if chat_open:
                    cdp.eval(
                        "(() => { const c = document.querySelector('.rx-job-chat-window #composer-row textarea');"
                        " c.value = '任务里说一句'; c.dispatchEvent(new Event('input', {bubbles: true}));"
                        " return true; })()"
                    )
                    cdp.click_js(
                        "[...document.querySelectorAll('.rx-job-chat-window #composer-row button')]"
                        ".find(b => b.textContent.trim() === '发送')"
                    )
                    sent = wait_for(
                        lambda: "任务里说一句" in (
                            cdp.eval(
                                "document.querySelector('.rx-job-chat-window #messages')?.innerText || ''"
                            )
                            or ""
                        )
                    )
                    checks.append(("the embedded composer streams and shows a task message", bool(sent), ""))
                # close and reopen: no conversation by default, then history loads in a fresh session
                cdp.click_js("document.querySelector('.rx-task-drawer-close')")
                wait_for(lambda: cdp.eval("!document.querySelector('.rx-task-drawer')") is True)
                cdp.click_js(
                    "[...document.querySelectorAll('#jobs-tree button')]"
                    ".find(x => x.textContent.trim() === '新任务')"
                )
                fresh = wait_for(
                    lambda: cdp.eval(
                        "!!document.querySelector('.rx-task-drawer') && !document.querySelector('.rx-job-chat-window')"
                    )
                    is True
                )
                if fresh:
                    wait_for(
                        lambda: cdp.eval(
                            "(() => { const d = document.querySelector('.rx-task-drawer');"
                            " return !!d && Math.abs(d.getBoundingClientRect().right - innerWidth) <= 1; })()"
                        )
                        is True
                    )
                    time.sleep(0.25)
                    cdp.click_js("document.querySelector('.rx-job-chat-placeholder')")
                history = wait_for(
                    lambda: "任务里说一句" in (
                        cdp.eval(
                            "document.querySelector('.rx-job-chat-window #messages')?.innerText || ''"
                        )
                        or ""
                    )
                )
                checks.append(
                    (
                        "reopening starts with no chat and loads the task history into a new session",
                        bool(fresh) and bool(history),
                        "",
                    )
                )
                cdp.click_js("document.querySelector('.rx-task-drawer-close')")
                wait_for(lambda: cdp.eval("!document.querySelector('.rx-task-drawer')") is True)
                gear = wait_for(
                    lambda: cdp.eval(
                        "!!document.querySelector('.rx-activity-strip .rx-activity-item .glyph.preset-workflow')"
                    )
                    is True
                )
                checks.append(("the job shows in the activity strip as the workflow preset", bool(gear), ""))
                gear_breath = cdp.eval(
                    "(() => { const g = document.querySelector('.rx-activity-strip .glyph.preset-workflow');"
                    " return g ? getComputedStyle(g).animationName : null; })()"
                )
                checks.append(("the job gear does not breathe", gear_breath == "none", f"animation={gear_breath}"))
                checks.append(("the page logs no console errors", not console_errors(cdp), ""))
        finally:
            os.chdir(home)
    return report(checks, gate="JOBS GATE")


if __name__ == "__main__":
    raise SystemExit(main())
