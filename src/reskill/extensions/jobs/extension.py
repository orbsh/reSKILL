"""Jobs and team-scoped tasks (ADR 0010, ADR 0015).

One built-in extension owns the task store, the runner, the task channels, the LLM tools and the
`/jobs` tree page. A task/job remains the only entity; it carries an explicit user/team scope, an
optional parent in the task tree, tags from a scoped tag forest, append-only text revisions, and one
task channel. Team memory lives in the same store with its own task-classification policy document.
"""

from __future__ import annotations

import functools
import json
from typing import Any, Literal

from pydantic import BaseModel, Field
from reflux.sdk import h

from reskill.core.ext.tools import ToolSpec
from reskill.chat import on_embedded_send, on_embedded_stop
from reskill.ext.activity import ActivityItem

from .page import PAGE, build_page, job_detail
from .runner import JobRunner
from .store import Job, SQLiteJobStore, build_store

__all__ = ["JobsConfig", "register"]


class JobsConfig(BaseModel):
    backend: Literal["sqlite", "postgres"] = "sqlite"
    database: str = ".reskill/jobs.sqlite3"
    dsn: str = ""
    concurrency: int = Field(default=4, ge=1, le=32)
    max_attempts: int = Field(default=2, ge=1, le=10)
    poll_interval: float = Field(default=0.5, ge=0.05, le=10.0)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _context(agent: Any, ctx: Any) -> Any:
    return getattr(agent, "context", None) or ctx


def _active_team(store: SQLiteJobStore, context: Any, user: str) -> str | None:
    """The current connection's team; metadata may name one, otherwise a sole membership."""
    metadata = getattr(context, "metadata", None) or {}
    for key in ("team_id", "team"):
        value = metadata.get(key)
        if isinstance(value, str) and value:
            return value if store.is_team_member(value, user) else None
    teams = store.teams_for_user(user)
    return teams[0].id if len(teams) == 1 else None


def _job_summary(store: SQLiteJobStore, job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "title": job.title,
        "status": job.status,
        "scope_kind": job.scope_kind,
        "scope_id": job.scope_id,
        "parent_id": job.parent_id,
        "channel_id": job.channel_id,
        "revision": job.revision,
        "importance": job.importance,
        "priority": job.priority,
        "scheduled_at": job.scheduled_at,
        "tags": [tag.name for tag in store.task_tags(job.id)],
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "last_error": job.last_error,
        "result": job.result[:500] if job.result else None,
        "created_at": job.created_at,
        "finished_at": job.finished_at,
    }


def register(api) -> None:
    config = api.config(JobsConfig)
    store = build_store(
        config.backend,
        config.database,
        config.dsn,
        max_attempts=config.max_attempts,
    )
    published: set[str] = set()

    def channel_store():
        from reskill import chat

        return chat.settings.channel_store

    def ensure_task_channel(job: Job) -> Job:
        """Create the task's own channel if it has none; membership starts with its creator."""
        if job.channel_id:
            return job
        channels = channel_store()
        create = getattr(channels, "create", None) if channels is not None else None
        if not callable(create):
            return job
        owner = job.owner or job.created_by or ""
        try:
            channel = create(
                owner,
                job.title,
                kind="task",
                task_id=job.id,
                members=[job.created_by] if job.created_by else None,
            )
        except TypeError:
            return job
        except Exception:
            return job
        return store.set_channel(job.id, channel.id) or job

    def publish_job(job: Job) -> None:
        key = f"job:{job.id}"
        if job.status in ("done", "failed", "cancelled"):
            published.discard(key)
            api.activity.remove(key)
            return
        published.add(key)
        api.activity.set(
            ActivityItem(
                key=key,
                kind="job",
                owner_id=job.owner,
                preset="workflow",
                active=job.status == "running",
                detail=functools.partial(job_detail, job),
                href=PAGE,
            )
        )

    runner = JobRunner(
        store,
        api.app.hooks,
        concurrency=config.concurrency,
        poll_interval=config.poll_interval,
        on_change=publish_job,
    )
    page = build_page(
        store,
        runner,
        publish=publish_job,
        channel_store_getter=channel_store,
        ensure_task_channel=ensure_task_channel,
    )

    @api.app.startup
    async def startup() -> None:
        store.recover_running()
        for job in store.list(statuses=("queued", "running"), limit=200):
            publish_job(job)
        runner.start()

    @api.app.shutdown
    async def shutdown() -> None:
        await runner.stop()
        for key in list(published):
            api.activity.remove(key)
        published.clear()
        store.close()

    api.page(PAGE, title="任务", auth=True)(page)
    api.uplink("jobs.chat.send", auth=True)(on_embedded_send)
    api.uplink("jobs.chat.stop", auth=True)(on_embedded_stop)

    def _nav_jobs(scope: Any, props: dict[str, Any]) -> Any:
        return h.link("任务", href=PAGE, id="nav-jobs", classes="is-hover-wash")

    api.region("nav", key="jobs")(_nav_jobs)

    @api.hooks.llm.tools
    async def tools(ctx: Any, agent: Any = None, message: str = "") -> list[ToolSpec]:
        context = _context(agent, ctx)
        user_id = getattr(context, "user_id", None)
        session_id = getattr(context, "session_id", None)
        if not user_id:
            return []
        user = str(user_id)
        team = _active_team(store, context, user)

        def channel_for(job: Job) -> Job:
            updated = ensure_task_channel(job)
            publish_job(updated)
            return updated

        def start_job(args: dict[str, Any]) -> str:
            title = str(args.get("title") or "").strip()
            prompt = str(args.get("prompt") or "").strip()
            if not title or not prompt:
                return _json({"error": "title 和 prompt 不能为空"})
            scope = str(args.get("scope") or "personal").strip().lower()
            if scope not in ("personal", "team"):
                return _json({"error": "scope 只能是 personal 或 team"})
            scope_kind, scope_id = "user", user
            if scope == "team":
                if not team:
                    return _json({"error": "当前没有可用的团队上下文"})
                scope_kind, scope_id = "team", team
            try:
                job = store.enqueue(
                    title,
                    prompt,
                    owner=user,
                    origin_session=str(session_id) if session_id else None,
                    max_attempts=config.max_attempts,
                    scope_kind=scope_kind,
                    scope_id=scope_id,
                    parent_id=str(args.get("parent_id") or "") or None,
                    created_by=user,
                    importance=int(args.get("importance") or 0),
                    priority=int(args.get("priority") or 0),
                    scheduled_at=str(args.get("scheduled_at") or "") or None,
                )
                if args.get("scheduled_at"):
                    job = store.set_scheduled(job.id, user, str(args.get("scheduled_at")))
                job = channel_for(job)
            except Exception as exc:  # noqa: BLE001 - a tool failure is a tool result
                return _json({"error": str(exc)})
            runner.wake()
            payload = _job_summary(store, job)
            payload["job_id"] = job.id
            return _json(payload)

        def list_jobs(args: dict[str, Any]) -> str:
            try:
                limit = int(args.get("limit", 20))
            except (TypeError, ValueError):
                limit = 20
            try:
                jobs = store.list_visible(user, limit=max(1, min(limit, 100)))
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"jobs": [_job_summary(store, job) for job in jobs]})

        def cancel_job(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            if not job_id:
                return _json({"error": "job_id 不能为空"})
            try:
                job = store.cancel(job_id, owner=user)
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            if job is None:
                return _json({"error": "任务不存在"})
            publish_job(job)
            return _json({"job_id": job.id, "status": job.status})

        def update_task(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            if not job_id:
                return _json({"error": "job_id 不能为空"})
            title = args.get("title")
            prompt = args.get("prompt")
            parent_id = args.get("parent_id") if "parent_id" in args else None
            try:
                job = store.update_task(
                    job_id,
                    user,
                    title=str(title) if title is not None else None,
                    prompt=str(prompt) if prompt is not None else None,
                    expected_revision=(
                        int(args["expected_revision"])
                        if args.get("expected_revision") is not None
                        else None
                    ),
                )
                if job is None:
                    return _json({"error": "任务不存在或无权修改"})
                if "parent_id" in args:
                    job = store.set_parent(job_id, user, str(parent_id) if parent_id else None)
                    if job is None:
                        return _json({"error": "任务不存在或无权修改"})
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json(_job_summary(store, job))

        def task_history(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            if not job_id:
                return _json({"error": "job_id 不能为空"})
            revisions = store.task_revisions(job_id, actor=user)
            return _json(
                {
                    "revisions": [
                        {
                            "revision": item.revision,
                            "actor": item.actor,
                            "operation": item.operation,
                            "title": item.title,
                            "prompt": item.prompt,
                            "created_at": item.created_at,
                        }
                        for item in revisions
                    ]
                }
            )

        def set_task_rank(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            axis = str(args.get("axis") or "").strip()
            raw = args.get("value")
            if not job_id or axis not in ("importance", "priority") or raw is None:
                return _json({"error": "需要 job_id、axis(importance|priority) 和 value"})
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return _json({"error": "value 必须是 0..5"})
            job = store.set_rank(job_id, user, axis, value)
            if job is None:
                return _json({"error": "任务不存在或无权修改"})
            publish_job(job)
            return _json(_job_summary(store, job))

        def schedule_task(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            if not job_id:
                return _json({"error": "job_id 不能为空"})
            scheduled_at = args.get("scheduled_at")
            value = str(scheduled_at).strip() if scheduled_at else None
            job = store.set_scheduled(job_id, user, value)
            if job is None:
                return _json({"error": "任务不存在或无权修改"})
            publish_job(job)
            return _json(_job_summary(store, job))

        def list_teams(_args: dict[str, Any]) -> str:
            teams = store.teams_for_user(user)
            return _json(
                {
                    "active_team": team,
                    "teams": [
                        {"id": item.id, "name": item.name, "role": store.team_role(item.id, user)}
                        for item in teams
                    ],
                }
            )

        def create_team(args: dict[str, Any]) -> str:
            name = str(args.get("name") or "").strip()
            team_id = str(args.get("team_id") or "").strip() or name
            if not name or not team_id:
                return _json({"error": "name 不能为空"})
            try:
                item = store.ensure_team(team_id, name)
                store.add_team_member(team_id, user, "owner")
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"team_id": item.id, "name": item.name})

        def add_team_member(args: dict[str, Any]) -> str:
            team_id = str(args.get("team_id") or team or "").strip()
            member = str(args.get("user_id") or "").strip()
            if not team_id or not member:
                return _json({"error": "team_id 和 user_id 不能为空"})
            if store.team_role(team_id, user) not in ("owner", "admin"):
                return _json({"error": "只有团队管理员可以添加成员"})
            try:
                store.add_team_member(team_id, member, "member")
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"team_id": team_id, "user_id": member, "ok": True})

        def get_team_policy(_args: dict[str, Any]) -> str:
            if not team:
                return _json({"error": "当前没有可用的团队上下文"})
            policy = store.get_policy(team)
            if policy is None:
                return _json({"team_id": team, "policy": None})
            return _json(
                {
                    "team_id": team,
                    "id": policy.id,
                    "title": policy.title,
                    "body": policy.body,
                    "revision": policy.revision,
                }
            )

        def memory_list(_args: dict[str, Any]) -> str:
            if not team:
                return _json({"error": "当前没有可用的团队上下文"})
            entries = store.memory_list(team)
            return _json(
                {
                    "team_id": team,
                    "memories": [
                        {
                            "id": item.id,
                            "kind": item.kind,
                            "title": item.title,
                            "revision": item.revision,
                            "updated_at": item.updated_at,
                        }
                        for item in entries
                    ],
                }
            )

        def memory_get(args: dict[str, Any]) -> str:
            if not team:
                return _json({"error": "当前没有可用的团队上下文"})
            memory_id = str(args.get("memory_id") or "").strip()
            item = store.memory_get(memory_id, team)
            if item is None:
                return _json({"error": "团队记忆不存在"})
            return _json(
                {
                    "id": item.id,
                    "kind": item.kind,
                    "title": item.title,
                    "body": item.body,
                    "revision": item.revision,
                }
            )

        def memory_put(args: dict[str, Any]) -> str:
            if not team:
                return _json({"error": "当前没有可用的团队上下文"})
            memory_id = str(args.get("memory_id") or "").strip() or None
            title = str(args.get("title") or "").strip()
            body = str(args.get("body") or "")
            if not title:
                if memory_id:
                    existing = store.memory_get(memory_id, team)
                    if existing is not None:
                        title = existing.title
                if not title:
                    return _json({"error": "title 不能为空"})
            try:
                if memory_id:
                    existing = store.memory_get(memory_id, team)
                    if existing is not None and existing.kind == "task_policy":
                        return _json({"error": "任务分类策略只读，不能通过记忆工具修改"})
                item = store.memory_put(
                    team,
                    title,
                    body,
                    user,
                    memory_id=memory_id,
                    expected_revision=(
                        int(args["expected_revision"])
                        if args.get("expected_revision") is not None
                        else None
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json(
                {
                    "id": item.id,
                    "title": item.title,
                    "revision": item.revision,
                    "updated_at": item.updated_at,
                }
            )

        def memory_delete(args: dict[str, Any]) -> str:
            if not team:
                return _json({"error": "当前没有可用的团队上下文"})
            memory_id = str(args.get("memory_id") or "").strip()
            try:
                deleted = store.memory_delete(memory_id, team, user)
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"deleted": deleted})

        def memory_history(args: dict[str, Any]) -> str:
            if not team:
                return _json({"error": "当前没有可用的团队上下文"})
            memory_id = str(args.get("memory_id") or "").strip()
            revisions = store.memory_revisions(memory_id, team)
            return _json(
                {
                    "revisions": [
                        {
                            "revision": item.revision,
                            "actor": item.actor,
                            "operation": item.operation,
                            "title": item.title,
                            "body": item.body,
                            "created_at": item.created_at,
                        }
                        for item in revisions
                    ]
                }
            )

        def _scope_for(args: dict[str, Any]) -> tuple[str, str] | None:
            scope = str(args.get("scope") or "personal").strip().lower()
            if scope == "team":
                return ("team", team) if team else None
            return ("user", user)

        def list_tag_forest(args: dict[str, Any]) -> str:
            target = _scope_for(args)
            if target is None:
                return _json({"error": "当前没有可用的团队上下文"})
            kind, sid = target
            payload = []
            for tree in store.tag_trees(kind, sid):
                payload.append(
                    {
                        "id": tree.id,
                        "name": tree.name,
                        "nodes": [
                            {
                                "id": node.id,
                                "parent_id": node.parent_id,
                                "name": node.name,
                            }
                            for node in store.tag_nodes(tree.id)
                        ],
                    }
                )
            return _json({"scope": kind, "trees": payload})

        def create_tag_tree(args: dict[str, Any]) -> str:
            target = _scope_for(args)
            if target is None:
                return _json({"error": "当前没有可用的团队上下文"})
            kind, sid = target
            try:
                tree = store.tag_tree_create(kind, sid, str(args.get("name") or ""))
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"id": tree.id, "name": tree.name, "scope": kind})

        def add_tag_node(args: dict[str, Any]) -> str:
            tree_id = str(args.get("tree_id") or "").strip()
            if not tree_id:
                return _json({"error": "tree_id 不能为空"})
            trees = {tree.id for kind, sid in [("user", user)] + ([("team", team)] if team else []) for tree in store.tag_trees(kind, sid)}
            if tree_id not in trees:
                return _json({"error": "标签树不存在或不属于当前范围"})
            try:
                node = store.tag_node_add(
                    tree_id,
                    str(args.get("name") or ""),
                    str(args.get("parent_id") or "") or None,
                )
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"id": node.id, "tree_id": node.tree_id, "name": node.name})

        def tag_task(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            tag_id = str(args.get("tag_node_id") or "").strip()
            if not job_id or not tag_id:
                return _json({"error": "job_id 和 tag_node_id 不能为空"})
            try:
                job = store.set_task_tag(job_id, user, tag_id)
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            if job is None:
                return _json({"error": "任务不存在或无权修改"})
            return _json(_job_summary(store, job))

        def invite_task_member(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            member = str(args.get("user_id") or "").strip()
            if not job_id or not member:
                return _json({"error": "job_id 和 user_id 不能为空"})
            job = store.get_for_user(job_id, user)
            if job is None:
                return _json({"error": "任务不存在或无权访问"})
            job = channel_for(job)
            if not job.channel_id:
                return _json({"error": "任务频道尚未创建"})
            channels = channel_store()
            add = getattr(channels, "add_member", None) if channels is not None else None
            if not callable(add):
                return _json({"error": "频道成员功能未启用"})
            try:
                add(job.channel_id, user, member)
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"ok": True, "job_id": job.id, "channel_id": job.channel_id, "user_id": member})

        return [
            ToolSpec(
                name="start_job",
                description=(
                    "创建一个任务并立即返回 job_id。scope 选 personal 或 team：先读取当前团队策略，"
                    "再决定个人任务还是团队任务；团队任务必须当前有团队上下文。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "任务标题"},
                        "prompt": {"type": "string", "description": "任务要执行的完整指令"},
                        "scope": {
                            "type": "string",
                            "enum": ["personal", "team"],
                            "description": "任务归属：personal 个人任务，team 团队任务",
                        },
                        "parent_id": {"type": "string", "description": "父任务 id，可省略"},
                        "importance": {"type": "integer", "minimum": 0, "maximum": 5},
                        "priority": {"type": "integer", "minimum": 0, "maximum": 5},
                        "scheduled_at": {"type": "string", "description": "定时执行时间（UTC ISO）；省略为立即排队"},
                    },
                    "required": ["title", "prompt"],
                },
                handler=start_job,
            ),
            ToolSpec(
                name="set_task_rank",
                description="设置任务的 rank：axis 为 importance（重要性）或 priority（优先级），value 0..5（0 清空）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string"},
                        "axis": {"type": "string", "enum": ["importance", "priority"]},
                        "value": {"type": "integer", "minimum": 0, "maximum": 5},
                    },
                    "required": ["job_id", "axis", "value"],
                },
                handler=set_task_rank,
            ),
            ToolSpec(
                name="schedule_task",
                description="把任务定时（pin/定时执行）；scheduled_at 为空或 null 则回到排队。",
                parameters={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string"},
                        "scheduled_at": {"type": "string", "description": "UTC ISO 时间，例 2026-12-30T09:00:00+00:00；传 null/空清除"},
                    },
                    "required": ["job_id"],
                },
                handler=schedule_task,
            ),
            ToolSpec(
                name="list_jobs",
                description="查看当前用户可见的任务（个人和所属团队）及状态、scope、频道。",
                parameters={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "description": "最多返回数量"}},
                    "required": [],
                },
                handler=list_jobs,
            ),
            ToolSpec(
                name="cancel_job",
                description="取消排队中的任务（个人任务只能本人，团队任务需要团队成员）。",
                parameters={
                    "type": "object",
                    "properties": {"job_id": {"type": "string"}},
                    "required": ["job_id"],
                },
                handler=cancel_job,
            ),
            ToolSpec(
                name="update_task",
                description="修改任务标题/指令/父任务；修改会写入任务历史。",
                parameters={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string"},
                        "title": {"type": "string"},
                        "prompt": {"type": "string"},
                        "parent_id": {"type": "string"},
                        "expected_revision": {"type": "integer"},
                    },
                    "required": ["job_id"],
                },
                handler=update_task,
            ),
            ToolSpec(
                name="task_history",
                description="查看任务文本修改历史。",
                parameters={
                    "type": "object",
                    "properties": {"job_id": {"type": "string"}},
                    "required": ["job_id"],
                },
                handler=task_history,
            ),
            ToolSpec(
                name="list_teams",
                description="查看当前用户所属团队和当前活动团队。",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=list_teams,
            ),
            ToolSpec(
                name="create_team",
                description="创建一个团队并把当前用户设为 owner。",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "team_id": {"type": "string", "description": "可省略，默认用 name"},
                    },
                    "required": ["name"],
                },
                handler=create_team,
            ),
            ToolSpec(
                name="add_team_member",
                description="把用户加入团队；只有团队 owner/admin 可以操作。",
                parameters={
                    "type": "object",
                    "properties": {"team_id": {"type": "string"}, "user_id": {"type": "string"}},
                    "required": ["user_id"],
                },
                handler=add_team_member,
            ),
            ToolSpec(
                name="get_team_policy",
                description="读取当前团队的任务归属与分类策略文档，用它在创建任务前判断个人还是团队。",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=get_team_policy,
            ),
            ToolSpec(
                name="team_memory_list",
                description="列出当前团队的文本记忆条目。",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=memory_list,
            ),
            ToolSpec(
                name="team_memory_get",
                description="读取一条团队记忆的正文。",
                parameters={
                    "type": "object",
                    "properties": {"memory_id": {"type": "string"}},
                    "required": ["memory_id"],
                },
                handler=memory_get,
            ),
            ToolSpec(
                name="team_memory_put",
                description="创建或修改团队记忆（文本）；修改会保留历史 revision。",
                parameters={
                    "type": "object",
                    "properties": {
                        "memory_id": {"type": "string", "description": "省略则新建"},
                        "title": {"type": "string"},
                        "body": {"type": "string"},
                        "expected_revision": {"type": "integer"},
                    },
                    "required": ["title", "body"],
                },
                handler=memory_put,
            ),
            ToolSpec(
                name="team_memory_delete",
                description="删除一条团队记忆（任务分类策略文档不能删除）。",
                parameters={
                    "type": "object",
                    "properties": {"memory_id": {"type": "string"}},
                    "required": ["memory_id"],
                },
                handler=memory_delete,
            ),
            ToolSpec(
                name="team_memory_history",
                description="查看一条团队记忆的历史 revision。",
                parameters={
                    "type": "object",
                    "properties": {"memory_id": {"type": "string"}},
                    "required": ["memory_id"],
                },
                handler=memory_history,
            ),
            ToolSpec(
                name="list_tag_forest",
                description="查看个人或当前团队的标签森林（多棵树及节点）。scope 选 personal 或 team。",
                parameters={
                    "type": "object",
                    "properties": {"scope": {"type": "string", "enum": ["personal", "team"]}},
                    "required": [],
                },
                handler=list_tag_forest,
            ),
            ToolSpec(
                name="create_tag_tree",
                description="在个人或当前团队的标签森林中创建一棵标签树。",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "scope": {"type": "string", "enum": ["personal", "team"]},
                    },
                    "required": ["name"],
                },
                handler=create_tag_tree,
            ),
            ToolSpec(
                name="add_tag_node",
                description="在一棵标签树中添加节点（可指定 parent_id 形成树内层级）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "tree_id": {"type": "string"},
                        "name": {"type": "string"},
                        "parent_id": {"type": "string"},
                    },
                    "required": ["tree_id", "name"],
                },
                handler=add_tag_node,
            ),
            ToolSpec(
                name="tag_task",
                description="给任务贴一个标签；同一棵树内只保留一个标签（替换旧标签）。",
                parameters={
                    "type": "object",
                    "properties": {"job_id": {"type": "string"}, "tag_node_id": {"type": "string"}},
                    "required": ["job_id", "tag_node_id"],
                },
                handler=tag_task,
            ),
            ToolSpec(
                name="invite_task_member",
                description="把一个用户邀请进任务的聊天频道；被邀请者可直接在频道聊天，只有 @agent 才触发 Agent。",
                parameters={
                    "type": "object",
                    "properties": {"job_id": {"type": "string"}, "user_id": {"type": "string"}},
                    "required": ["job_id", "user_id"],
                },
                handler=invite_task_member,
            ),
        ]

    @api.hooks.llm.system_prompt
    async def system_prompt(ctx: Any, agent: Any = None, message: str = "") -> str:
        context = _context(agent, ctx)
        user_id = getattr(context, "user_id", None)
        if not user_id:
            return ""
        user = str(user_id)
        team = _active_team(store, context, user)
        text = (
            "当用户要求把工作放到后台稍后执行，或任务耗时较长、不需要本轮立即等待结果时，"
            "调用 start_job 创建任务；创建前先看当前团队策略（get_team_policy），按策略决定 "
            "scope=personal 或 team。任务可以在任务页的树和标签森林中查看；每个任务有独立频道，"
            "频道里只有 @agent 消息才会触发 Agent 回答。团队记忆用 team_memory_* 工具读写。"
        )
        if team:
            policy = store.get_policy(team)
            if policy is not None:
                text += f"\n当前团队 {team} 的任务分类策略：\n{policy.body}"
        return text
