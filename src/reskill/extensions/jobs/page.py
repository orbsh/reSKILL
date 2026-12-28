"""The `/jobs` kanban view: jobs grouped by status, with create/cancel/retry actions."""

from __future__ import annotations

from typing import Any

from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.id_color import id_color

from .store import Job, SQLiteJobStore

PAGE = "/jobs"
COLUMNS = (
    ("queued", "排队"),
    ("running", "运行中"),
    ("done", "完成"),
    ("failed", "失败"),
)

__all__ = ["PAGE", "build_page", "job_detail"]


def job_detail(job: Job) -> Accrete:
    """The job's detail content, shared by the `/jobs` card and the activity hover panel."""
    summary = job.result if job.status == "done" else (job.last_error or "")
    return h.frame(
        h.text(job.title, classes=["rx-job-title"]),
        h.text(
            f"{job.id} · 尝试 {job.attempts}/{job.max_attempts}",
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


class _CardActions:
    """Attach action closures for one card without leaking the store into the template."""

    def __init__(
        self,
        store: SQLiteJobStore,
        user: str,
        job_id: str,
        publish: Any = None,
    ) -> None:
        self._store = store
        self._user = user
        self._job_id = job_id
        self._publish = publish

    def _changed(self, job: Job | None) -> None:
        if job is not None and self._publish is not None:
            self._publish(job)

    def cancel(self, _value: Any = None) -> None:
        self._changed(self._store.cancel(self._job_id, self._user))

    def retry(self, _value: Any = None) -> None:
        self._changed(self._store.retry(self._job_id, self._user))


def build_page(store: SQLiteJobStore, runner: Any, publish: Any = None):
    def page(ctx: Any, match: Any = None) -> Accrete:
        user = getattr(ctx, "user", None)
        if not user:
            return h.frame(
                h.text("登录后查看后台任务", variant="muted"),
                id="jobs-page",
                classes=["rx-jobs-page"],
            )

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
            )
            if publish is not None:
                publish(job)
            runner.wake()
            ctx.go(PAGE)

        jobs = store.list(owner=user, limit=200)
        board: list[Accrete] = []
        for status, label in COLUMNS:
            column_jobs = [job for job in jobs if job.status == status]
            cards: list[Accrete] = []
            for job in column_jobs:
                actions = _CardActions(store, user, job.id, publish=publish)
                actions_ref = actions

                def _cancel(_value: Any = None, ref: Any = actions_ref, c: Any = ctx) -> None:
                    ref.cancel(_value)
                    c.go(PAGE)

                def _retry(_value: Any = None, ref: Any = actions_ref, c: Any = ctx) -> None:
                    ref.retry(_value)
                    c.go(PAGE)

                node = h.frame(
                    job_detail(job),
                    h.frame(
                        *(
                            [h.loom(h.button("取消"), sink=_cancel, submit=["button"])]
                            if job.status == "queued"
                            else []
                        ),
                        *(
                            [h.loom(h.button("重试"), sink=_retry, submit=["button"])]
                            if job.status in ("failed", "cancelled")
                            else []
                        ),
                        horizontal=True,
                        classes=["rx-job-actions"],
                    ),
                    classes=[
                        "rx-job-card",
                        f"rx-job-{job.status}",
                        id_color(f"job:{job.id}"),
                    ],
                    id=f"job-card-{job.id}",
                )
                cards.append(node)
            board.append(
                h.frame(
                    h.text(f"{label} · {len(column_jobs)}", variant="heading-3", classes=["rx-job-column-title"]),
                    *cards,
                    classes=["rx-jobs-column", f"rx-jobs-column-{status}"],
                    id=f"jobs-column-{status}",
                )
            )

        return h.frame(
            h.text("任务看板", variant="heading-1"),
            h.text("后台任务按状态显示；任务详情和永久记录来自 jobs store。", variant="muted"),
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
            h.frame(*board, horizontal=True, classes=["rx-jobs-board"], id="jobs-board"),
            classes=["rx-jobs-page"],
            variant="scroll-page",
            id="jobs-page",
        )

    return page
