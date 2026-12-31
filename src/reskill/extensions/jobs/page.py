"""The `/jobs` task index: toolbar + fluxen tree rows + a right-side detail drawer.

The index is title-first: each row shows the status mark, title, importance/priority rank fuses and
the scoped tag component; clicking a title opens the fixed detail drawer (no index reflow). The
toolbar's leading `+` opens the new-task drawer, and the toolbar's pickers filter/sort the visible
tasks. Team classification policy, tag forest and channel actions stay inside the drawer.
"""

from __future__ import annotations

from typing import Any

from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.icons import icon
from reskill.id_color import id_color

from .store import Job, SQLiteJobStore, TagNode, TagTree

PAGE = "/jobs"
DRAWER_SLOT = "jobs.task_drawer"
CHAT_SLOT = "jobs.task_chat"

__all__ = ["PAGE", "DRAWER_SLOT", "CHAT_SLOT", "build_page", "job_detail"]

_STAR_SVG = (
    '<svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" aria-hidden="true">'
    '<path d="M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.12 2.12 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.12 2.12 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.12 2.12 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.12 2.12 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.12 2.12 0 0 0 1.597-1.16z"/>'
    '</svg>'
)
_FLAME_SVG = (
    '<svg viewBox="-6.5 -19 288 288" width="13" height="13" fill="currentColor" aria-hidden="true">'
    '<path d="M128 239C76 239 39 205 39 158c0-38 23-64 48-91 17-19 27-39 29-56 27 22 42 48 44 76 16-11 27-25 34-43 25 29 42 64 42 106 0 53-40 89-108 89Z"/>'
    '</svg>'
)
_RANK_AXES = (
    ("importance", "重要性", _STAR_SVG, "oklch(0.78 0.16 78)"),
    ("priority", "优先级", _FLAME_SVG, "oklch(0.60 0.22 28)"),
)


def _status_mark(job: Job) -> Accrete:
    if job.status == "running":
        return h.glyph(preset="workflow", size="16px", classes=["rx-task-status", "rx-task-status-running"])
    if job.status == "done":
        return h.glyph(preset="done", size="16px", classes=["rx-task-status", "rx-task-status-done"])
    if job.status == "failed":
        return h.glyph(preset="alert", size="16px", classes=["rx-task-status", "rx-task-status-failed"])
    if job.status == "scheduled":
        return icon("pin", ["rx-task-status", "rx-task-status-scheduled"])
    if job.status == "cancelled":
        return icon("close", ["rx-task-status", "rx-task-status-cancelled"])
    return icon("clock", ["rx-task-status", "rx-task-status-queued"])


def _scope_mark(job: Job) -> Accrete:
    name = "user" if job.scope_kind == "user" else "team"
    return icon(name, ["rx-task-scope-mark", f"rx-task-scope-{job.scope_kind}"])


def job_detail(job: Job, *, show_title: bool = True) -> Accrete:
    """The task's detail content, shared by the delivery row and the activity hover panel."""
    summary = job.result if job.status == "done" else (job.last_error or "")
    return h.frame(
        *([h.text(job.title, classes=["rx-job-title"])] if show_title else []),
        h.text(
            f"{job.id} · {job.scope_kind}:{job.scope_id or '-'} · {job.status} · "
            f"尝试 {job.attempts}/{job.max_attempts} · rev {job.revision} · "
            f"重要性 {job.importance} · 优先级 {job.priority}",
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
                    h.text(f"{'  ' * depth}· {node.name}", variant="muted", classes=["text-sm"])
                )
                walk(node.id, depth + 1)

        walk(None, 1)
        blocks.append(h.frame(*lines, classes=["rx-tag-tree"]))
    return blocks


_CHAT_GROUP_PATHS = [
    "M10 7h44a7 7 0 0 1 7 7v21a7 7 0 0 1-7 7H32L18 54V42H10a7 7 0 0 1-7-7V14a7 7 0 0 1 7-7z",
    "M19 21a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11z",
    "M32 18a6 6 0 1 0 0 12 6 6 0 0 0 0-12z",
    "M45 21a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11z",
    "M9 38c1.2-5 5-7.8 10-7.8s8.8 2.8 10 7.8",
    "M23 38c1.2-5 5-7.8 9-7.8s7.8 2.8 9 7.8",
    "M37 38c1.2-5 5-7.8 8-7.8s6.8 2.8 8 7.8",
]


def _chat_watermark() -> Accrete:
    return h.frame(
        h.svg(
            *[h.path(d) for d in _CHAT_GROUP_PATHS],
            classes=["rx-icon", "rx-job-chat-watermark-group"],
            width="64px",
            height="64px",
        ),
        h.svg(
            h.path("M22 4v36M4 22h36"),
            classes=["rx-icon", "rx-job-chat-watermark-plus"],
            width="44px",
            height="44px",
        ),
        horizontal=True,
        classes=["rx-job-chat-watermark"],
    )


def _value_slot(job_id: str, tree_id: str) -> str:
    return f"jobs.tag.value.{job_id}.{tree_id}"


def _menu_slot(job_id: str, tree_id: str) -> str:
    return f"jobs.tag.menu.{job_id}.{tree_id}"


def _write_slot(ctx: Any, name: str, payload: Any) -> None:
    ctx.slot(name).set({"type": "text", "slot": {"value": {"default": payload}}})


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

        def _payload(node: Any) -> Any:
            named = ctx.name_landings(node, path="layout")
            return (
                named.model_dump(mode="json", by_alias=True, exclude_none=True)
                if hasattr(named, "model_dump")
                else named
            )

        def set_drawer(node: Any) -> None:
            """Place a drawer under a transparent scrim; a click outside closes the drawer."""
            scrim = h.loom(
                h.button(children=[], classes=["rx-task-drawer-scrim"]),
                submit=["button"],
                id="task-drawer-scrim",
                dest={'value': lambda _value: drawer_close()},
            )
            ctx.slot(DRAWER_SLOT).set(
                _payload(h.frame(scrim, node, classes=["rx-task-drawer-shell"]))
            )

        def reset_chat(job: Job | None = None) -> None:
            import reskill.chat as chat_module

            chat_module.discard_embedded(ctx)
            try:
                if job is not None:
                    placeholder = h.loom(
                        h.button(children=[_chat_watermark()], classes=["rx-job-chat-placeholder"]),
                        submit=["button"],
                        id=f"job-chat-placeholder-{job.id}",
                        dest={'value': lambda _value, target=job: open_chat(target)},
                    )
                    ctx.slot(CHAT_SLOT).set(_payload(placeholder))
                else:
                    ctx.slot(CHAT_SLOT).set(
                        _payload(h.frame(id="task-chat-empty", classes=["rx-job-chat-empty"]))
                    )
            except Exception:
                pass

        def drawer_close() -> None:
            reset_chat()
            ctx.data.pop("jobs_drawer_job", None)
            ctx.slot(DRAWER_SLOT).set(
                _payload(h.frame(id="task-drawer-empty", classes=["rx-task-drawer-empty"]))
            )

        def open_chat(job: Job) -> None:
            """Open an embedded conversation for this task channel inside the detail drawer."""
            job = ensure_channel(job)
            if not job.channel_id:
                return
            import reskill.chat as chat_module

            chat = chat_module.embedded_state(ctx, job.channel_id)
            window = chat_module.conversation_window(ctx, chat)
            named = ctx.name_landings(window, path="layout")
            payload = (
                named.model_dump(mode="json", by_alias=True, exclude_none=True)
                if hasattr(named, "model_dump")
                else named
            )
            ctx.slot(CHAT_SLOT).set(payload)

        def show_new() -> None:
            reset_chat()
            ctx.data.pop("jobs_drawer_job", None)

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

            close = h.loom(
                h.button("×", classes=["rx-task-drawer-close"]),
                submit=["button"],
                id="task-drawer-close",
                dest={'value': lambda _value: drawer_close()},
            )
            panel = h.frame(
                h.frame(
                    h.text("新建任务", classes=["rx-task-drawer-title"]),
                    close,
                    horizontal=True,
                    classes=["rx-task-drawer-head"],
                ),
                h.text(
                    "可直接填写创建；也可以对 Agent 说让它在后台创建任务（start_job 工具）。",
                    variant="muted",
                    classes=["text-sm"],
                ),
                h.loom(
                    h.input(tag="title", slot={'placeholder': "任务标题"}),
                    h.input(tag="prompt", multiline=True, slot={'placeholder': "任务指令"}),
                    h.button("创建任务"),
                    submit=["enter", "button"],
                    reset="clear",
                    classes=["rx-job-create"],
                    id="job-create",
                    dest={'value': create},
                ),
                classes=["rx-task-drawer"],
                id="task-detail-panel",
            )
            set_drawer(panel)

        def show_detail(job: Job) -> None:
            if ctx.data.get("jobs_drawer_job") != job.id:
                reset_chat(job)
                ctx.data["jobs_drawer_job"] = job.id
            tags = store.task_tags(job.id)
            actions: list[Accrete] = []

            if job.channel_id:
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
                        h.input(tag="member", slot={'placeholder': "邀请用户到频道"}),
                        h.button("邀请"),
                        submit=["enter", "button"],
                        reset="clear",
                        classes=["rx-job-invite"],
                        id=f"job-invite-{job.id}",
                        dest={'value': invite},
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
                    h.loom(h.button("取消"), submit=["button"], id=f"job-cancel-{job.id}", dest={'value': cancel})
                )
            if job.status in ("failed", "cancelled"):
                actions.append(
                    h.loom(h.button("重试"), submit=["button"], id=f"job-retry-{job.id}", dest={'value': retry})
                )

            close = h.loom(
                h.button("×", classes=["rx-task-drawer-close"]),
                submit=["button"],
                id="task-drawer-close",
                dest={'value': lambda _value: drawer_close()},
            )
            body_parts: list[Accrete] = [
                job_detail(job, show_title=False),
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
                    body_parts.append(
                        h.frame(
                            h.text("任务分类策略", variant="heading-3"),
                            h.text(policy.body, variant="muted", classes=["text-sm"]),
                            classes=["rx-team-policy"],
                        )
                    )
            panel = h.frame(
                h.frame(
                    h.text(job.title, classes=["rx-task-drawer-title"]),
                    close,
                    horizontal=True,
                    classes=["rx-task-drawer-head"],
                ),
                h.frame(*body_parts, classes=["rx-task-drawer-body"]),
                h.frame(id="task-chat-host", classes=["rx-job-chat-host"], slot={'value': ctx.slot(CHAT_SLOT)}),
                classes=["rx-task-drawer", f"rx-task-{job.status}", id_color(f"job:{job.id}")],
                id="task-detail-panel",
            )
            set_drawer(panel)

        def tag_sink(payload: Any, job_id: str, tree_id: str) -> None:
            """Handle `["add", []]` / `["add", [ids...]]` / `["delete", [ids...]]` from `h.tag`."""
            job = store.get_for_user(job_id, user)
            if job is None:
                return
            tree = next((t for t in store.tag_trees(job.scope_kind, job.scope_id or user) if t.id == tree_id), None)
            if tree is None:
                return
            data = payload if isinstance(payload, list) else []
            op = str(data[0]) if data else ""
            raw_ids = data[1] if len(data) > 1 and isinstance(data[1], list) else []
            nodes = store.tag_nodes(tree_id)
            by_id = {node.id: node for node in nodes}
            children_of: dict[str | None, list[TagNode]] = {}
            for node in nodes:
                children_of.setdefault(node.parent_id, []).append(node)

            def pairs(items: list[TagNode]) -> list[list[str]]:
                return [[node.id, node.name] for node in items]

            if op == "delete":
                store.set_task_tag_path(job_id, user, tree_id, [])
                _write_slot(ctx, _menu_slot(job_id, tree_id), ["option", 1, []])
                _write_slot(ctx, _value_slot(job_id, tree_id), [])
                return
            if op != "add":
                return
            ids = [str(item) for item in raw_ids]
            if not ids:
                _write_slot(
                    ctx, _menu_slot(job_id, tree_id), ["option", 1, pairs(children_of.get(None, []))]
                )
                return
            parent: str | None = None
            path: list[TagNode] = []
            for node_id in ids:
                node = by_id.get(node_id)
                if node is None or node.parent_id != parent:
                    _write_slot(ctx, _menu_slot(job_id, tree_id), ["option", 1, []])
                    return
                path.append(node)
                parent = node.id
            if store.set_task_tag_path(job_id, user, tree_id, [node.id for node in path]) is None:
                return
            _write_slot(
                ctx,
                _menu_slot(job_id, tree_id),
                ["option", len(path) + 1, pairs(children_of.get(path[-1].id, []))],
            )
            _write_slot(ctx, _value_slot(job_id, tree_id), pairs(path))

        def tag_control(job: Job, tree: TagTree) -> Accrete:
            path = store.task_tag_path(job.id, tree.id)
            default = [[node.id, node.name] for node in path]
            return h.tag(
                id=f"task:{job.id}:tag:{tree.id}",
                placeholder="添加标签",
                leaf_only=False,
                clearable=True,
                slot={'value': {'name': _value_slot(job.id, tree.id), 'default': default}, 'options': {'name': _menu_slot(job.id, tree.id)}},
                dest={'value': lambda value, jid=job.id, tid=tree.id: tag_sink(value, jid, tid)},
            )

        def rank_control(job: Job, axis: str, label: str, unit: str, tint: str) -> Accrete:
            def set_value(value: Any, job_id: str = job.id, axis: str = axis) -> None:
                data = value if isinstance(value, dict) else {}
                raw = data.get(axis)
                try:
                    score = int(raw) if raw is not None else 0
                except (TypeError, ValueError):
                    score = 0
                updated = store.set_rank(job_id, user, axis, score)
                if updated is not None and publish is not None:
                    publish(updated)

            current = getattr(job, axis) or 0
            return h.loom(
                h.picker(
                    tag=axis,
                    kind={
                        "type": "number",
                        "min": 1,
                        "max": 5,
                        "step": 1,
                        "unit": unit,
                        "tint": tint,
                        "quick": True,
                    },
                    dir="row",
                    classes=["rx-task-rank", f"rx-task-rank-{axis}"],
                    id=f"rank-{axis}-{job.id}",
                    slot={'value': {'default': current if current else None}},
                ),
                submit=["change"],
                id=f"rank-loom-{axis}-{job.id}",
                classes=["rx-task-rank-loom"],
                dest={'value': set_value},
            )

        def view_value(key: str, default: str = "all") -> str:
            view = ctx.data.get("jobs_view")
            if isinstance(view, dict):
                raw = view.get(key)
                if isinstance(raw, str) and raw:
                    return raw
            return default

        def apply_view(value: Any) -> None:
            data = value if isinstance(value, dict) else {}
            view = {
                "status": str(data.get("status") or "all"),
                "scope": str(data.get("scope") or "all"),
                "sort": str(data.get("sort") or "recent"),
                "order": str(data.get("order") or "desc"),
            }
            ctx.data["jobs_view"] = view
            ctx.go(PAGE)

        def filter_picker(name: str, candidates: list[str], current: str, variants: list[str] | None = None) -> Accrete:
            return h.picker(
                tag=name,
                kind={"type": "text", "candidates": candidates},
                expand=True,
                classes=["rx-toolbar-picker", *(variants or [])],
                id=f"jobs-filter-{name}",
                slot={'value': {'default': current}},
            )

        jobs = store.list_visible(user, limit=500)
        status_filter = view_value("status")
        scope_filter = view_value("scope")
        sort_key = view_value("sort", "recent")
        order = view_value("order", "desc")
        if status_filter != "all":
            jobs = [job for job in jobs if job.status == status_filter]
        if scope_filter == "personal":
            jobs = [job for job in jobs if job.scope_kind == "user"]
        elif scope_filter == "team":
            jobs = [job for job in jobs if job.scope_kind == "team"]

        def sort_key_of(job: Job) -> tuple[Any, ...]:
            if sort_key == "importance":
                return (job.importance, job.created_at, job.id)
            if sort_key == "priority":
                return (job.priority, job.created_at, job.id)
            if sort_key == "title":
                return (job.title.lower(), job.created_at, job.id)
            return (job.created_at, job.id)

        reverse = order != "asc"
        jobs.sort(key=sort_key_of, reverse=reverse)

        children_of: dict[str | None, list[Job]] = {}
        for job in jobs:
            children_of.setdefault(job.parent_id, []).append(job)

        def tree_entries(all_jobs: list[Job]) -> list[Accrete]:
            ids = {job.id for job in all_jobs}
            roots = [job for job in all_jobs if not job.parent_id or job.parent_id not in ids]
            roots.sort(key=sort_key_of, reverse=reverse)
            entries: list[Accrete] = []

            def emit(job: Job, parent_path: str) -> None:
                path = f"{parent_path}/{job.id}" if parent_path else job.id
                title = job.title or "(未命名任务)"
                tags = [tag_control(job, tree) for tree in store.tag_trees(job.scope_kind, job.scope_id or user)]
                row_children: list[Accrete] = [
                    _status_mark(job),
                    _scope_mark(job),
                    h.loom(
                        h.button(title, classes=["rx-task-title"]),
                        submit=["button"],
                        id=f"job-open-{job.id}",
                        dest={'value': lambda _value, target=job: show_detail(target)},
                    ),
                    h.frame(
                        *[
                            rank_control(job, axis, label, unit, tint)
                            for axis, label, unit, tint in _RANK_AXES
                        ],
                        classes=["rx-task-ranks"],
                    ),
                ]
                if tags:
                    row_children.append(h.frame(*tags, classes=["rx-task-tags"]))
                row = h.frame(
                    *row_children,
                    horizontal=True,
                    classes=["rx-task-row-main"],
                    id=f"job-row-{job.id}",
                )
                entries.append(
                    h.entry(
                        row,
                        id=path,
                        classes=[
                            f"rx-task-{job.status}",
                            f"rx-task-owner-{job.scope_kind}",
                            id_color(f"job:{job.id}"),
                        ],
                    )
                )
                kids = children_of.get(job.id, [])
                kids.sort(key=sort_key_of, reverse=reverse)
                for child in kids:
                    emit(child, path)

            for root in roots:
                emit(root, "")
            return entries

        toolbar = h.frame(
            h.loom(
                h.button(children=[icon("plus")], classes=["rx-toolbar-add"]),
                submit=["button"],
                id="job-add",
                dest={'value': lambda _value: show_new()},
            ),
            h.loom(
                filter_picker("status", ["all", "queued", "running", "scheduled", "done", "failed", "cancelled"], status_filter),
                filter_picker("scope", ["all", "personal", "team"], scope_filter),
                filter_picker("sort", ["recent", "importance", "priority", "title"], sort_key),
                filter_picker("order", ["desc", "asc"], order),
                submit=["change"],
                id="jobs-filters",
                dest={'value': apply_view},
            ),
            horizontal=True,
            classes=["rx-jobs-toolbar"],
            id="jobs-toolbar",
        )

        sections: list[Accrete] = [
            toolbar,
            h.tiles(
                *tree_entries(jobs),
                tree=True,
                guides=True,
                indent="1.1rem",
                classes=["rx-task-tree"],
                id="jobs-tree",
            ),
        ]

        return h.frame(
            *sections,
            h.frame(id="task-drawer-host", classes=["rx-task-drawer-host"], slot={'value': ctx.slot(DRAWER_SLOT)}),
            classes=["rx-jobs-page"],
            variant="scroll-page",
            id="jobs-page",
        )

    return page
