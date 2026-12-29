#!/usr/bin/env python3
"""Jobs gate — `/jobs` task tree, tag forest and team section in a real browser.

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
            done = seeded.enqueue("已完成任务", "做完了", owner="local-user")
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
            seeded.enqueue("团队子任务", "子指令", owner="local-user", scope_kind="team", scope_id="team-a", parent_id=parent.id)
            tree = seeded.tag_tree_create("team", "team-a", "状态")
            node = seeded.tag_node_add(tree.id, "待办")
            seeded.set_task_tag(parent.id, "local-user", node.id)
            seeded.close()

            with open_page(app=app, path="/jobs", settle=0.8) as (cdp, _base):
                drawn = wait_for(lambda: "任务树" in (cdp.eval("document.body.innerText") or ""))
                checks.append(("the jobs page draws a task tree", bool(drawn), ""))
                columns = cdp.eval(
                    "['queued','running','done','failed']"
                    ".filter(s => document.getElementById('jobs-column-' + s)).length"
                ) or 0
                checks.append(("no kanban columns remain", columns == 0, f"columns={columns}"))
                text = cdp.eval("document.body.innerText") or ""
                checks.append(
                    (
                        "seeded personal and team tasks show in the tree",
                        "已完成任务" in text and "失败任务" in text
                        and "团队根任务" in text and "团队子任务" in text,
                        "",
                    )
                )
                checks.append(
                    (
                        "task rows default to titles without an open drawer",
                        "团队根任务" in text and cdp.eval("!document.querySelector('.rx-task-drawer')") is True,
                        "",
                    )
                )
                before = cdp.eval(
                    "(() => { const b = [...document.querySelectorAll('button')]"
                    ".find(x => x.textContent.trim() === '团队根任务');"
                    " const row = b && b.closest('.tree-row');"
                    " const scope = document.querySelector('.rx-task-scope');"
                    " return row && scope ? {row: row.getBoundingClientRect().width,"
                    " scope: scope.getBoundingClientRect().width} : null; })()"
                )
                cdp.click_js(
                    "[...document.querySelectorAll('button')]"
                    ".find(x => x.textContent.trim() === '团队根任务')"
                )
                opened = wait_for(lambda: cdp.eval("!!document.querySelector('.rx-task-drawer')") is True)
                checks.append(("clicking a title slides the detail drawer in from the right", bool(opened), ""))
                landed = wait_for(
                    lambda: cdp.eval(
                        "(() => { const d = document.querySelector('.rx-task-drawer');"
                        " return !!d && Math.abs(d.getBoundingClientRect().right - innerWidth) <= 1; })()"
                    )
                    is True
                )
                drawer = cdp.eval(
                    "(() => { const d = document.querySelector('.rx-task-drawer'); if (!d) return null;"
                    " const r = d.getBoundingClientRect(); const cs = getComputedStyle(d);"
                    " return {position: cs.position, right: Math.round(r.right), innerWidth: innerWidth,"
                    " text: d.innerText, animation: cs.animationName}; })()"
                ) or {}
                checks.append(
                    (
                        "the drawer is fixed at the right edge and shows team policy and tag forest",
                        drawer.get("position") == "fixed"
                        and abs(int(drawer.get("right", 0)) - int(drawer.get("innerWidth", 0))) <= 1
                        and "任务分类策略" in str(drawer.get("text", ""))
                        and "标签森林" in str(drawer.get("text", ""))
                        and "待办" in str(drawer.get("text", "")),
                        f"landed={landed} position={drawer.get('position')}",
                    )
                )
                after = cdp.eval(
                    "(() => { const b = [...document.querySelectorAll('button')]"
                    ".find(x => x.textContent.trim() === '团队根任务');"
                    " const row = b && b.closest('.tree-row');"
                    " const scope = document.querySelector('.rx-task-scope');"
                    " return row && scope ? {row: row.getBoundingClientRect().width,"
                    " scope: scope.getBoundingClientRect().width} : null; })()"
                )
                same = (
                    before is not None
                    and after is not None
                    and abs(float(before["row"]) - float(after["row"])) < 0.5
                    and abs(float(before["scope"]) - float(after["scope"])) < 0.5
                )
                checks.append(
                    (
                        "opening the drawer leaves the index geometry unchanged",
                        bool(same),
                        f"before={before} after={after}",
                    )
                )
                if cdp.eval("!!document.querySelector('.rx-task-drawer-close')") is True:
                    cdp.click_js("document.querySelector('.rx-task-drawer-close')")
                closed = wait_for(lambda: cdp.eval("!document.querySelector('.rx-task-drawer')") is True)
                checks.append(
                    (
                        "the drawer closes without redrawing the index",
                        bool(closed),
                        str(cdp.eval("document.querySelector('.rx-task-drawer')?.className")),
                    )
                )
                has_form = cdp.eval(
                    "!!(document.getElementById('job-create') "
                    "&& document.querySelector('#job-create input') "
                    "&& document.querySelector('#job-create textarea'))"
                )
                checks.append(("the create form has title and prompt", bool(has_form), ""))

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
                landed = wait_for(lambda: "新任务" in (cdp.eval("document.body.innerText") or ""))
                checks.append(("creating a job shows its card", bool(landed), ""))
                gear = wait_for(
                    lambda: cdp.eval(
                        "!!document.querySelector('.rx-activity-strip .rx-activity-item .glyph.preset-workflow')"
                    )
                    is True
                )
                checks.append(
                    (
                        "the job shows in the activity strip as the workflow preset",
                        bool(gear),
                        "",
                    )
                )
                gear_breath = cdp.eval(
                    "(() => { const g = document.querySelector('.rx-activity-strip .glyph.preset-workflow');"
                    " return g ? getComputedStyle(g).animationName : null; })()"
                )
                checks.append(
                    (
                        "the job gear does not breathe",
                        gear_breath == "none",
                        f"animation={gear_breath}",
                    )
                )
                checks.append(("the page logs no console errors", not console_errors(cdp), ""))
        finally:
            os.chdir(home)
    return report(checks, gate="JOBS GATE")


if __name__ == "__main__":
    raise SystemExit(main())
