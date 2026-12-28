"""The background job runner.

One asyncio task polls the store and runs claimed jobs up to the configured concurrency. The
agent executor uses a fresh headless ReskillModel turn with the job owner's identity; it never
writes chat messages and has no browser connection.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any

from reflux.logs import event as log_event

from .store import Job, SQLiteJobStore

__all__ = ["JobRunner", "run_agent_job"]


async def run_agent_job(job: Job, hooks: Any) -> str:
    """Execute one job as a new headless agent turn on the job owner's identity."""
    from reskill.model import ReskillModel, Turn

    model = ReskillModel(
        user_id=job.owner,
        session_id=f"job:{job.id}",
        hooks=hooks,
        include_history=False,
    )
    chunks: list[str] = []
    async for item in model.reply([Turn("user", job.prompt)]):
        if isinstance(item, str):
            chunks.append(item)
    return "".join(chunks)


class JobRunner:
    """Claim and execute queued jobs; an injectable execute callable is used by tests."""

    def __init__(
        self,
        store: SQLiteJobStore,
        hooks: Any,
        *,
        concurrency: int = 4,
        poll_interval: float = 0.5,
        execute: Any = None,
        on_change: Any = None,
    ) -> None:
        self._store = store
        self._hooks = hooks
        self._concurrency = max(1, int(concurrency))
        self._poll_interval = max(0.05, float(poll_interval))
        self._execute = execute
        self._on_change = on_change
        self._loop_task: asyncio.Task | None = None
        self._active: set[asyncio.Task] = set()
        self._wake = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closing = False

    def start(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._closing = False
        self._loop_task = self._loop.create_task(self._run_loop())

    async def stop(self) -> None:
        self._closing = True
        task, self._loop_task = self._loop_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        active = list(self._active)
        for item in active:
            item.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        self._active.clear()

    def wake(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(self._wake.set)
                return
            except RuntimeError:
                pass
        self._wake.set()

    def _notify(self, job_id: str) -> None:
        if self._on_change is None:
            return
        try:
            job = self._store.get(job_id)
            if job is not None:
                self._on_change(job)
        except Exception:
            pass

    async def _run_loop(self) -> None:
        try:
            while not self._closing:
                while len(self._active) < self._concurrency:
                    job = self._store.claim()
                    if job is None:
                        break
                    task = asyncio.create_task(self._run_job(job))
                    self._active.add(task)
                    task.add_done_callback(self._active.discard)
                    self._notify(job.id)
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=self._poll_interval)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
        except asyncio.CancelledError:
            raise

    async def _run_job(self, job: Job) -> None:
        try:
            execute = self._execute or run_agent_job
            result = execute(job, self._hooks)
            if inspect.isawaitable(result):
                result = await result
            if isinstance(result, str):
                text = result
            else:
                text = json.dumps(result, ensure_ascii=False, default=str)
            self._store.complete(job.id, text)
            log_event("jobs.completed", job=job.id, owner=job.owner)
            self._notify(job.id)
        except asyncio.CancelledError:
            try:
                self._store.release(job.id)
                self._notify(job.id)
            except Exception:
                pass
            raise
        except Exception as exc:  # noqa: BLE001 - a failed job is recorded as data
            error = str(exc)
            self._store.fail(job.id, error)
            log_event("jobs.failed", level="warning", job=job.id, owner=job.owner, error=error)
            self._notify(job.id)
            self.wake()
