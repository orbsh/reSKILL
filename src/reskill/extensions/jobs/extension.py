"""Jobs: durable background agent work with a kanban view (ADR 0010).

One built-in extension owns the job store, the runner, the LLM tools and the `/jobs` page. A job
is the only entity: its status is the board column. The agent tool only enqueues and returns at
once; the runner executes a headless ReskillModel turn on the job owner's identity.
"""

from __future__ import annotations

import functools
import json
from typing import Any

from pydantic import BaseModel, Field
from reflux.sdk import h

from reskill.core.ext.tools import ToolSpec
from reskill.ext.activity import ActivityItem

from .page import PAGE, build_page, job_detail
from .runner import JobRunner
from .store import Job, SQLiteJobStore

__all__ = ["JobsConfig", "register"]


class JobsConfig(BaseModel):
    database: str = ".reskill/jobs.sqlite3"
    concurrency: int = Field(default=4, ge=1, le=32)
    max_attempts: int = Field(default=2, ge=1, le=10)
    poll_interval: float = Field(default=0.5, ge=0.05, le=10.0)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _job_summary(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "title": job.title,
        "status": job.status,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "last_error": job.last_error,
        "result": job.result[:500] if job.result else None,
        "created_at": job.created_at,
        "finished_at": job.finished_at,
    }


def register(api) -> None:
    config = api.config(JobsConfig)
    store = SQLiteJobStore(config.database, max_attempts=config.max_attempts)
    published: set[str] = set()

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
    page = build_page(store, runner, publish=publish_job)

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

    api.page(PAGE, title="任务看板", auth=True)(page)

    def _nav_jobs(scope: Any, props: dict[str, Any]) -> Any:
        return h.link("看板", href=PAGE, id="nav-jobs", classes="is-hover-wash")

    api.region("nav", key="jobs")(_nav_jobs)

    @api.hooks.llm.tools
    async def tools(ctx: Any, agent: Any = None, message: str = "") -> list[ToolSpec]:
        context = getattr(agent, "context", None) or ctx
        user_id = getattr(context, "user_id", None)
        session_id = getattr(context, "session_id", None)
        if not user_id:
            return []

        def start_job(args: dict[str, Any]) -> str:
            title = str(args.get("title") or "").strip()
            prompt = str(args.get("prompt") or "").strip()
            if not title or not prompt:
                return _json({"error": "title 和 prompt 不能为空"})
            try:
                job = store.enqueue(
                    title,
                    prompt,
                    owner=str(user_id),
                    origin_session=str(session_id) if session_id else None,
                    max_attempts=config.max_attempts,
                )
            except Exception as exc:  # noqa: BLE001 - a tool failure is a tool result
                return _json({"error": str(exc)})
            publish_job(job)
            runner.wake()
            return _json({"job_id": job.id, "status": job.status})

        def list_jobs(args: dict[str, Any]) -> str:
            try:
                limit = int(args.get("limit", 20))
            except (TypeError, ValueError):
                limit = 20
            try:
                jobs = store.list(owner=str(user_id), limit=max(1, min(limit, 100)))
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            return _json({"jobs": [_job_summary(job) for job in jobs]})

        def cancel_job(args: dict[str, Any]) -> str:
            job_id = str(args.get("job_id") or "").strip()
            if not job_id:
                return _json({"error": "job_id 不能为空"})
            try:
                job = store.cancel(job_id, owner=str(user_id))
            except Exception as exc:  # noqa: BLE001
                return _json({"error": str(exc)})
            if job is None:
                return _json({"error": "任务不存在"})
            publish_job(job)
            return _json({"job_id": job.id, "status": job.status})

        return [
            ToolSpec(
                name="start_job",
                description=(
                    "创建一个后台任务并立即返回 job_id；任务会在后台稍后执行，不要在工具调用里等待结果。"
                    "当用户要求稍后执行、耗时较长或无需本轮立即回答的工作时使用。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "任务标题"},
                        "prompt": {"type": "string", "description": "任务要执行的完整指令"},
                    },
                    "required": ["title", "prompt"],
                },
                handler=start_job,
            ),
            ToolSpec(
                name="list_jobs",
                description="查看当前用户的后台任务及状态；结果来自 /jobs 看板同一份 store。",
                parameters={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "description": "最多返回数量"}},
                    "required": [],
                },
                handler=list_jobs,
            ),
            ToolSpec(
                name="cancel_job",
                description="取消当前用户排队中的后台任务；运行中的任务不能通过此工具强制结束。",
                parameters={
                    "type": "object",
                    "properties": {"job_id": {"type": "string"}},
                    "required": ["job_id"],
                },
                handler=cancel_job,
            ),
        ]

    @api.hooks.llm.system_prompt
    async def system_prompt(ctx: Any, agent: Any = None, message: str = "") -> str:
        context = getattr(agent, "context", None) or ctx
        if not getattr(context, "user_id", None):
            return ""
        return (
            "当用户要求把工作放到后台稍后执行，或任务耗时较长、不需要本轮立即等待结果时，"
            "调用 start_job 创建后台任务；start_job 会立即返回 job_id，不要等待执行完成。"
            "用户可以在 /jobs 看板查看任务和结果。"
        )
