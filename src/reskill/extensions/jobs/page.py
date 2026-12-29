"""The `/jobs` task view: personal and team task trees plus tag forests (ADR 0015).

The kanban columns are gone. Tasks stay one row/entity; a task tree shows parent/child structure,
tag forests show independent classification trees, and team sections carry the team's task
classification policy and team tag forest. Each task links to its own member chat channel.
"""

from __future__ import annotations

from typing import Any

from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.id_color import id_color

from .store import Job, SQLiteJobStore, TagNode, TagTree

PAGE = "/jobs"

__all__ = ["PAGE", "build_page", "job_detail"]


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
            ctx.go(PAGE)

        def open_channel(channel_id: str) -> None:
            ctx.data["channel_id"] = channel_id
            ctx.data.pop("chat", None)
            refresh = getattr(getattr(__import__("reskill.chat", fromlist=["settings"]), "settings", None), "channel_refresh", None)
            if callable(refresh):
                try:
                    refresh(ctx)
                except Exception:
                    pass
            ctx.go("/chat")

        def task_node(job: Job, children: list[Job], depth: int, scope_kind: str, scope_id: str) -> Accrete:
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
                    ctx.go(PAGE)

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
                ctx.go(PAGE)

            def retry(_value: Any = None, job_id: str = job.id) -> None:
                updated = store.retry(job_id, owner=user)
                if updated is not None and publish is not None:
                    publish(updated)
                ctx.go(PAGE)

            if job.status == "queued":
                actions.append(
                    h.loom(h.button("取消"), sink=cancel, submit=["button"], id=f"job-cancel-{job.id}")
                )
            if job.status in ("failed", "cancelled"):
                actions.append(
                    h.loom(h.button("重试"), sink=retry, submit=["button"], id=f"job-retry-{job.id}")
                )
            tag_row = (
                h.text("标签: " + " / ".join(tag.name for tag in tags), variant="muted", classes=["text-sm"])
                if tags
                else None
            )
            return h.frame(
                job_detail(job),
                *([tag_row] if tag_row is not None else []),
                *(
                    [h.frame(*actions, horizontal=True, classes=["rx-job-actions"])]
                    if actions
                    else []
                ),
                *[task_node(child, children_of.get(child.id, []), depth + 1, scope_kind, scope_id) for child in children],
                classes=["rx-job-node", f"rx-job-{job.status}"],
                id=f"job-node-{job.id}",
            )

        jobs = store.list_visible(user, limit=500)
        children_of: dict[str | None, list[Job]] = {}
        by_scope: dict[tuple[str, str], list[Job]] = {}
        for job in jobs:
            by_scope.setdefault((job.scope_kind, job.scope_id or user), []).append(job)
            children_of.setdefault(job.parent_id, []).append(job)

        sections: list[Accrete] = [
            h.text("任务树", variant="heading-1"),
            h.text(
                "任务按个人/团队范围显示为树，标签由各自范围的标签森林管理；看板列已取消。",
                variant="muted",
            ),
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
            ids = {job.id for job in scope_jobs}
            roots = [
                job
                for job in scope_jobs
                if not job.parent_id or job.parent_id not in ids
            ]
            roots.sort(key=lambda item: (item.sort_order, item.created_at, item.id))
            label = "个人任务" if scope_kind == "user" else f"团队任务 · {scope_id}"
            section: list[Accrete] = [
                h.text(label, variant="heading-2", classes=["rx-scope-title"]),
                *_tag_forest_node(store, scope_kind, scope_id),
                *[
                    task_node(root, children_of.get(root.id, []), 0, scope_kind, scope_id)
                    for root in roots
                ],
            ]
            if scope_kind == "team":
                policy = store.get_policy(scope_id)
                if policy is not None:
                    section.insert(
                        1,
                        h.frame(
                            h.text("任务分类策略", variant="heading-3"),
                            h.text(policy.body, variant="muted", classes=["text-sm"]),
                            classes=["rx-team-policy"],
                        ),
                    )
            sections.append(
                h.frame(
                    *section,
                    classes=["rx-task-scope", f"rx-task-scope-{scope_kind}"],
                    id=f"task-scope-{scope_kind}-{scope_id}",
                )
            )

        return h.frame(
            *sections,
            classes=["rx-jobs-page"],
            variant="scroll-page",
            id="jobs-page",
        )

    return page
