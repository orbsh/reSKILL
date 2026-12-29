"""The `/jobs` task index: compact title tree with a right-side detail drawer.

The index shows only task titles (personal and team scopes, nested by parent). Clicking a title
opens the task detail in a fixed drawer that slides from the right over the page; the index itself
keeps its width and scroll position. Team classification policy, tag forest, channel actions and
task history stay inside the drawer so the index stays a plain title list.
"""

from __future__ import annotations

from typing import Any

from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.id_color import id_color

from .store import Job, SQLiteJobStore, TagNode

PAGE = "/jobs"
DRAWER_SLOT = "jobs.task_drawer"

__all__ = ["PAGE", "DRAWER_SLOT", "build_page", "job_detail"]


def job_detail(job: Job) -> Accrete:
    """The task's detail content, shared by the tree node and the activity hover panel."""
    summary = job.result if job.status == "done" else (job.last_error or "")
    return h.frame(
        h.text(job.title, classes=["rx-job-title"]),
        h.text(
            f"{job.id} · {job.scope_kind}:{job.scope_id or '-'} · {job.status} · "
            f"尝试 {job.attempts}/{job.max_attempts} · rev {job.revision}",
            variant="muted",
            classes=["text-sm"],
        ),
        *(
            [h.text(job.prompt, variant="muted", classes=["text-sm", "rx-job-summary"])]
            if job.prompt
            else []
        ),
        *(
            [h.text(summary, variant="muted", classes=["text-sm", "rx-job-summary"])]
            if summary
            else []
        ),
        classes=["rx-job-detail"],
    )


def _tag_forest_node(store: SQLiteJobStore, scope_kind: str, scope_id: str) -> list[Accrete]:
    trees = store.tag_trees(scope_kind, scope_id)
    if not trees:
        return []
    blocks: list[Accrete] = [h.text("标签森林", variant="heading-3")]
    for tree in trees:
        nodes = store.tag_nodes(tree.id)
        lines = [h.text(tree.name, variant="muted", classes=["text-sm"])]
        by_parent: dict[str | None, list[TagNode]] = {}
        for node in nodes:
            by_parent.setdefault(node.parent_id, []).append(node)

        def walk(parent: str | None, depth: int) -> None:
            for node in by_parent.get(parent, []):
                lines.append(
                    h.text(
                        f"{'  ' * depth}· {node.name}",
                        variant="muted",
                        classes=["text-sm"],
                    )
                )
                walk(node.id, depth + 1)

        walk(None, 1)
        blocks.append(h.frame(*lines, classes=["rx-tag-tree"]))
    return blocks


def build_page(
    store: SQLiteJobStore,
    runner: Any,
    publish: Any = None,
    *,
    channel_store_getter: Any = None,
    ensure_task_channel: Any = None,
):
    def page(ctx: Any, match: Any = None) -> Accrete:
        user = getattr(ctx, "user", None)
        if not user:
            return h.frame(
                h.text("登录后查看后台任务", variant="muted"),
                id="jobs-page",
                classes=["rx-jobs-page"],
            )

        def ensure_channel(job: Job) -> Job:
            if ensure_task_channel is not None:
                return ensure_task_channel(job)
            return job

        def set_drawer(node: Any) -> None:
            named = ctx.name_landings(node, path="layout")
            payload = (
                named.model_dump(mode="json", by_alias=True, exclude_none=True)
                if hasattr(named, "model_dump")
                else named
            )
            ctx.slot(DRAWER_SLOT).set(payload)

        def drawer_close() -> None:
            set_drawer(h.frame(id="task-drawer-empty", classes=["rx-task-drawer-empty"]))

        def open_channel(channel_id: str) -> None:
            ctx.data["channel_id"] = channel_id
            ctx.data.pop("chat", None)
            import reskill.chat as chat_module

            refresh = getattr(chat_module.settings, "channel_refresh", None)
            if callable(refresh):
                try:
                    refresh(ctx)
                except Exception:
                    pass
            ctx.go("/chat")

        def show_detail(job: Job) -> None:
            tags = store.task_tags(job.id)
            actions: list[Accrete] = []

            if job.channel_id:
                actions.append(
                    h.loom(
                        h.button("打开频道", classes=["rx-job-channel-open"]),
                        sink=lambda _value, cid=job.channel_id: open_channel(cid),
                        submit=["button"],
                        id=f"job-channel-{job.id}",
                    )
                )

                def invite(_value: Any, job_id: str = job.id) -> None:
                    data = _value if isinstance(_value, dict) else {}
                    member = str(data.get("member") or "").strip()
                    if not member:
                        return
                    channels = channel_store_getter() if channel_store_getter is not None else None
                    add = getattr(channels, "add_member", None) if channels is not None else None
                    if callable(add):
                        try:
                            add(job.channel_id, user, member)
                        except Exception:
                            pass
                    refreshed = store.get(job_id)
                    if refreshed is not None:
                        show_detail(refreshed)

                actions.append(
                    h.loom(
                        h.input(tag="member", placeholder="邀请用户到频道"),
                        h.button("邀请"),
                        sink=invite,
                        submit=["enter", "button"],
                        reset="clear",
                        classes=["rx-job-invite"],
                        id=f"job-invite-{job.id}",
                    )
                )

            def cancel(_value: Any = None, job_id: str = job.id) -> None:
                updated = store.cancel(job_id, owner=user)
                if updated is not None and publish is not None:
                    publish(updated)
                if updated is not None:
                    show_detail(updated)

            def retry(_value: Any = None, job_id: str = job.id) -> None:
                updated = store.retry(job_id, owner=user)
                if updated is not None and publish is not None:
                    publish(updated)
                if updated is not None:
                    show_detail(updated)

            if job.status == "queued":
                actions.append(
                    h.loom(h.button("取消"), sink=cancel, submit=["button"], id=f"job-cancel-{job.id}")
                )
            if job.status in ("failed", "cancelled"):
                actions.append(
                    h.loom(h.button("重试"), sink=retry, submit=["button"], id=f"job-retry-{job.id}")
                )

            close = h.loom(
                h.button("×", classes=["rx-task-drawer-close"]),
                sink=lambda _value: drawer_close(),
                submit=["button"],
                id="task-drawer-close",
            )
            parts: list[Accrete] = [
                h.frame(
                    h.text(job.title, classes=["rx-task-drawer-title"]),
                    close,
                    horizontal=True,
                    classes=["rx-task-drawer-head"],
                ),
                job_detail(job),
                *(
                    [
                        h.text(
                            "标签: " + " / ".join(tag.name for tag in tags),
                            variant="muted",
                            classes=["text-sm"],
                        )
                    ]
                    if tags
                    else []
                ),
                *(
                    [h.frame(*actions, horizontal=True, classes=["rx-job-actions"])]
                    if actions
                    else []
                ),
                *_tag_forest_node(store, job.scope_kind, job.scope_id or user),
            ]
            if job.scope_kind == "team":
                policy = store.get_policy(job.scope_id or "")
                if policy is not None:
                    parts.append(
                        h.frame(
                            h.text("任务分类策略", variant="heading-3"),
                            h.text(policy.body, variant="muted", classes=["text-sm"]),
                            classes=["rx-team-policy"],
                        )
                    )
            panel = h.frame(
                *parts,
                classes=["rx-task-drawer", f"rx-task-{job.status}", id_color(f"job:{job.id}")],
                id="task-detail-panel",
            )
            set_drawer(panel)

        def create(_value: Any = None) -> None:
            data = _value if isinstance(_value, dict) else {}
            title = str(data.get("title") or "").strip()
            prompt = str(data.get("prompt") or "").strip()
            if not title or not prompt:
                return
            job = store.enqueue(
                title,
                prompt,
                owner=user,
                origin_session=None,
                scope_kind="user",
                scope_id=user,
                created_by=user,
            )
            job = ensure_channel(job)
            if publish is not None:
                publish(job)
            runner.wake()
            drawer_close()
            ctx.go(PAGE)

        jobs = store.list_visible(user, limit=500)
        children_of: dict[str | None, list[Job]] = {}
        by_scope: dict[tuple[str, str], list[Job]] = {}
        for job in jobs:
            by_scope.setdefault((job.scope_kind, job.scope_id or user), []).append(job)
            children_of.setdefault(job.parent_id, []).append(job)

        def tree_entries(scope_jobs: list[Job]) -> list[Accrete]:
            """Flat path rows for fluxen's `tree`: `parent/child` is the nesting, order is sibling order."""
            ids = {job.id for job in scope_jobs}
            roots = [job for job in scope_jobs if not job.parent_id or job.parent_id not in ids]
            roots.sort(key=lambda item: (item.sort_order, item.created_at, item.id))
            entries: list[Accrete] = []

            def emit(job: Job, parent_path: str) -> None:
                path = f"{parent_path}/{job.id}" if parent_path else job.id
                title = job.title or "(未命名任务)"
                entries.append(
                    h.entry(
                        h.loom(
                            h.button(title, classes=["rx-task-title"]),
                            sink=lambda _value, target=job: show_detail(target),
                            submit=["button"],
                            id=f"job-open-{job.id}",
                        ),
                        id=path,
                        classes=[f"rx-task-{job.status}", id_color(f"job:{job.id}")],
                    )
                )
                kids = children_of.get(job.id, [])
                kids.sort(key=lambda item: (item.sort_order, item.created_at, item.id))
                for child in kids:
                    emit(child, path)

            for root in roots:
                emit(root, "")
            return entries

        sections: list[Accrete] = [
            h.text("任务树", variant="heading-1"),
            h.text("默认只显示标题；点击标题在右侧展开任务详情。", variant="muted"),
            h.loom(
                h.input(tag="title", placeholder="任务标题"),
                h.input(tag="prompt", placeholder="任务指令", multiline=True),
                h.button("创建任务"),
                sink=create,
                submit=["enter", "button"],
                reset="clear",
                classes=["rx-job-create"],
                id="job-create",
            ),
        ]

        for (scope_kind, scope_id), scope_jobs in by_scope.items():
            label = "个人任务" if scope_kind == "user" else f"团队任务 · {scope_id}"
            sections.append(
                h.frame(
                    h.text(label, variant="heading-2", classes=["rx-scope-title"]),
                    h.tree(
                        *tree_entries(scope_jobs),
                        guides=True,
                        indent="1.1rem",
                        classes=["rx-task-tree"],
                    ),
                    classes=["rx-task-scope", f"rx-task-scope-{scope_kind}"],
                    id=f"task-scope-{scope_kind}-{scope_id}",
                )
            )

        return h.frame(
            *sections,
            h.frame(source=ctx.slot(DRAWER_SLOT), id="task-drawer-host", classes=["rx-task-drawer-host"]),
            classes=["rx-jobs-page"],
            variant="scroll-page",
            id="jobs-page",
        )

    return page
