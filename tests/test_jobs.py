"""Jobs: durable background work, one entity, runner and `/jobs` board."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from reskill.core.context import AgentContext
from reskill.extensions.jobs.runner import JobRunner
from reskill.extensions.jobs.store import SQLiteJobStore
from tests.fakes import FakeDevice, all_ids, all_texts, run_sync
from tests.harness import fresh_app, register


class JobStoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.store = SQLiteJobStore(str(Path(self._dir.name) / "jobs.sqlite3"), max_attempts=2)

    def tearDown(self) -> None:
        self.store.close()
        os.chdir(self._old)
        self._dir.cleanup()

    def test_enqueue_claim_complete_and_owner_listing(self) -> None:
        first = self.store.enqueue("hello", "say hi", owner="u1", origin_session="s1")
        self.assertEqual(first.status, "queued")
        self.store.enqueue("other", "no", owner="u2")
        self.assertEqual([job.id for job in self.store.list(owner="u1")], [first.id])
        claimed = self.store.claim()
        assert claimed is not None
        self.assertEqual(claimed.id, first.id)
        self.assertEqual(claimed.status, "running")
        self.assertEqual(claimed.attempts, 1)
        done = self.store.complete(claimed.id, "hi")
        assert done is not None
        self.assertEqual(done.status, "done")
        self.assertEqual(done.result, "hi")
        second = self.store.claim()
        assert second is not None
        self.assertEqual(second.owner, "u2")
        self.assertIsNone(self.store.claim())

    def test_failure_retries_then_fails_and_retry_resets(self) -> None:
        job = self.store.enqueue("fail", "boom", owner="u1")
        claimed = self.store.claim()
        assert claimed is not None
        retried = self.store.fail(claimed.id, "first error")
        assert retried is not None
        self.assertEqual(retried.status, "queued")
        self.assertEqual(retried.last_error, "first error")
        claimed = self.store.claim()
        assert claimed is not None
        failed = self.store.fail(claimed.id, "second error")
        assert failed is not None
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.last_error, "second error")
        self.assertIsNotNone(failed.finished_at)
        retried = self.store.retry(job.id, owner="u1")
        assert retried is not None
        self.assertEqual(retried.status, "queued")
        self.assertEqual(retried.attempts, 0)
        self.assertIsNone(self.store.retry(job.id, owner="u2"))

    def test_cancel_only_queued_and_owner_scoped(self) -> None:
        job = self.store.enqueue("cancel", "no", owner="u1")
        self.assertIsNone(self.store.cancel(job.id, owner="u2"))
        cancelled = self.store.cancel(job.id, owner="u1")
        assert cancelled is not None
        self.assertEqual(cancelled.status, "cancelled")

    def test_recover_running_requeues_or_fails_exhausted(self) -> None:
        one = self.store.enqueue("one", "no", owner="u1")
        two = self.store.enqueue("two", "no", owner="u1", max_attempts=1)
        self.store.claim()
        self.store.claim()
        self.assertEqual(self.store.recover_running(), 2)
        self.assertEqual(self.store.get(one.id).status, "queued")
        self.assertEqual(self.store.get(two.id).status, "failed")


class JobRunnerCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.store = SQLiteJobStore(str(Path(self._dir.name) / "jobs.sqlite3"), max_attempts=2)

    def tearDown(self) -> None:
        self.store.close()
        os.chdir(self._old)
        self._dir.cleanup()

    def test_runner_claims_and_completes_a_job(self) -> None:
        seen: list[str] = []

        async def execute(job, hooks):
            seen.append(job.id)
            return "done"

        async def scenario() -> None:
            runner = JobRunner(self.store, None, concurrency=2, poll_interval=0.05, execute=execute)
            job = self.store.enqueue("work", "do it", owner="u1")
            runner.start()
            try:
                for _ in range(100):
                    current = self.store.get(job.id)
                    if current and current.status == "done":
                        break
                    await asyncio.sleep(0.02)
            finally:
                await runner.stop()
            current = self.store.get(job.id)
            assert current is not None
            self.assertEqual(current.status, "done")
            self.assertEqual(current.result, "done")
            self.assertEqual(seen, [job.id])

        asyncio.run(scenario())

    def test_runner_notifies_on_claim_and_completion(self) -> None:
        seen: list[tuple[str, str | None]] = []

        async def execute(job, hooks):
            return "ok"

        async def scenario() -> None:
            runner = JobRunner(
                self.store,
                None,
                concurrency=1,
                poll_interval=0.05,
                execute=execute,
                on_change=lambda job: seen.append((job.status, job.result)),
            )
            job = self.store.enqueue("work", "do it", owner="u1")
            runner.start()
            try:
                for _ in range(100):
                    current = self.store.get(job.id)
                    if current and current.status == "done":
                        break
                    await asyncio.sleep(0.02)
            finally:
                await runner.stop()
            self.assertIn(("running", None), seen)
            self.assertIn(("done", "ok"), seen)

        asyncio.run(scenario())

    def test_runner_records_failure(self) -> None:
        async def execute(job, hooks):
            raise RuntimeError("nope")

        async def scenario() -> None:
            runner = JobRunner(self.store, None, concurrency=1, poll_interval=0.05, execute=execute)
            job = self.store.enqueue("bad", "do it", owner="u1", max_attempts=1)
            runner.start()
            try:
                for _ in range(100):
                    current = self.store.get(job.id)
                    if current and current.status == "failed":
                        break
                    await asyncio.sleep(0.02)
            finally:
                await runner.stop()
            current = self.store.get(job.id)
            assert current is not None
            self.assertEqual(current.status, "failed")
            self.assertIn("nope", current.last_error or "")

        asyncio.run(scenario())


class JobsExtensionCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.path = str(Path(self._dir.name) / "jobs.sqlite3")
        self.app = fresh_app()
        register(self.app, "jobs", config={"database": self.path, "poll_interval": 0.05}, auth=False)
        self.module = sys.modules["reskill.extensions.jobs.extension"]
        # Do not leave a runner task attached when a test only inspects tools/page.
        self._old_run = sys.modules["reskill.extensions.jobs.runner"].run_agent_job
        sys.modules["reskill.extensions.jobs.runner"].run_agent_job = self._fake_agent
        self.device = FakeDevice(path="/jobs", app=self.app)
        self.device.data["user"] = "u1"

    def tearDown(self) -> None:
        sys.modules["reskill.extensions.jobs.runner"].run_agent_job = self._old_run
        os.chdir(self._old)
        self._dir.cleanup()

    @staticmethod
    async def _fake_agent(job, hooks):
        return "ok"

    def _tools(self, context):
        async def call():
            return await self.app.hooks.dispatch("llm.tools", context, None, "hello")

        return [item for group in run_sync(call()) for item in (group or [])]

    def test_tools_capture_owner_and_only_enqueue(self) -> None:
        context = AgentContext(user_id="u1", session_id="s1")
        tools = {item.name: item for item in self._tools(context)}
        self.assertIn("start_job", tools)
        result = json.loads(tools["start_job"].handler({"title": "标题", "prompt": "指令"}))
        self.assertIn("job_id", result)
        self.assertEqual(result["status"], "queued")
        listed = json.loads(tools["list_jobs"].handler({}))
        self.assertEqual(listed["jobs"][0]["title"], "标题")
        cancelled = json.loads(tools["cancel_job"].handler({"job_id": result["job_id"]}))
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self._tools(AgentContext()), [])

    def test_page_draws_task_tree_and_cards(self) -> None:
        ctx = self.app.context(self.device)
        store = SQLiteJobStore(self.path)
        try:
            job = store.enqueue("卡片标题", "任务指令", owner="u1")
        finally:
            store.close()

        async def draw() -> None:
            await self.app._draw(self.device)

        run_sync(draw())
        frames = self.device.frames
        ids = [node_id for frame in frames for op in frame for node_id in all_ids(op.get("data"))]
        self.assertIn("jobs-page", ids)
        self.assertIn("jobs-toolbar", ids)
        self.assertIn("jobs-tree", ids)
        self.assertIn("job-add", ids)
        self.assertIn(f"job-open-{job.id}", ids)
        texts = "\n".join(
            text for frame in frames for op in frame for text in all_texts(op.get("data"))
        )
        self.assertNotIn("任务树", texts)
        self.assertIn("卡片标题", texts)
        self.assertNotIn("个人任务", texts)


if __name__ == "__main__":
    unittest.main()
