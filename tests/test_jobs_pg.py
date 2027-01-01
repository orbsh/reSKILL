"""PostgreSQL jobs peer store: parity, claim locking and SQLite copy (ADR 0015 stage 2)."""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - optional test dependency
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]

from reskill.extensions.jobs.store import (
    PostgresJobStore,
    SQLiteJobStore,
    build_store,
    copy_sqlite_to_postgres,
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _postgres_bin() -> tuple[Path, Path | None] | None:
    import shutil

    initdb = shutil.which("initdb")
    if not initdb:
        return None
    binary = Path(initdb).resolve()
    share = binary.parent.parent / "share" / "postgresql"
    return binary.parent, share if (share / "postgres.bki").is_file() else None


@unittest.skipUnless(psycopg is not None and _postgres_bin() is not None, "needs psycopg and postgres")
class PostgresJobStoreCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        binary, share = _postgres_bin()  # type: ignore[misc]
        cls.port = _free_port()
        cls.data = root / "data"
        command = [
            str(binary / "initdb"),
            "-D",
            str(cls.data),
            "-A",
            "trust",
            "-U",
            "postgres",
            "--no-locale",
            "-E",
            "UTF8",
        ]
        if share is not None:
            command[1:1] = ["-L", str(share)]
        subprocess.run(command, check=True, capture_output=True, text=True)
        subprocess.run(
            [
                str(binary / "pg_ctl"),
                "-D",
                str(cls.data),
                "-o",
                f"-k {root} -p {cls.port} -h 127.0.0.1",
                "-l",
                str(root / "postgres.log"),
                "start",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        cls.dsn = f"postgresql://postgres@127.0.0.1:{cls.port}/postgres"
        cls.binary = binary

    @classmethod
    def tearDownClass(cls) -> None:
        subprocess.run(
            [str(cls.binary / "pg_ctl"), "-D", str(cls.data), "stop", "-m", "immediate"],
            capture_output=True,
            text=True,
        )
        cls.tmp.cleanup()

    def setUp(self) -> None:
        with psycopg.connect(self.dsn) as conn:  # type: ignore[union-attr]
            with conn.cursor() as cur:
                cur.execute(
                    "DROP TABLE IF EXISTS task_tag, tag_node, tag_tree, job_revision,"
                    " team_memory_revision, team_memory, team_member, team, job CASCADE"
                )
        self.store = PostgresJobStore(self.dsn, max_attempts=2)

    def tearDown(self) -> None:
        self.store.close()

    def test_build_store_selects_the_peer(self) -> None:
        built = build_store("postgres", "unused.sqlite3", self.dsn, max_attempts=2)
        self.assertIsInstance(built, PostgresJobStore)
        built.close()

    def test_lifecycle_matches_sqlite(self) -> None:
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
        self.assertEqual((done.status, done.result), ("done", "hi"))
        second = self.store.claim()
        assert second is not None and second.owner == "u2"
        self.assertIsNone(self.store.claim())

    def test_failure_retry_cancel_recover_and_schedule(self) -> None:
        job = self.store.enqueue("fail", "boom", owner="u1")
        self.store.claim()
        retried = self.store.fail(job.id, "first error")
        assert retried is not None and retried.status == "queued"
        self.store.claim()
        failed = self.store.fail(job.id, "second error")
        assert failed is not None and failed.status == "failed" and failed.finished_at
        self.assertEqual(self.store.retry(job.id, owner="u1").status, "queued")
        self.assertIsNone(self.store.retry(job.id, owner="u2"))
        self.assertIsNone(self.store.cancel(job.id, owner="u2"))
        self.assertEqual(self.store.cancel(job.id, owner="u1").status, "cancelled")
        one = self.store.enqueue("one", "no", owner="u1")
        exhausted = self.store.enqueue("two", "no", owner="u1", max_attempts=1)
        self.store.claim()
        self.store.claim()
        self.assertEqual(self.store.recover_running(), 2)
        self.assertEqual(self.store.get(one.id).status, "queued")
        self.assertEqual(self.store.get(exhausted.id).status, "failed")
        scheduled = self.store.set_scheduled(one.id, "u1", "2999-01-01T00:00:00+00:00")
        assert scheduled is not None and scheduled.status == "scheduled"
        self.assertIsNone(self.store.claim())

    def test_team_memory_tags_and_revisions(self) -> None:
        self.store.ensure_team("acme", "Acme")
        self.store.add_team_member("acme", "u1")
        self.store.add_team_member("acme", "u1", role="admin")
        self.assertEqual(self.store.team_role("acme", "u1"), "admin")
        policy = self.store.get_policy("acme")
        assert policy is not None and policy.kind == "task_policy"
        self.store.set_policy("acme", "按区域分类", "u1")
        self.assertEqual(self.store.get_policy("acme").revision, 2)
        memory = self.store.memory_put("acme", "客户名单", "A 客户", "u1")
        updated = self.store.memory_put("acme", "客户名单", "A + B", "u1", memory_id=memory.id)
        self.assertEqual(updated.revision, 2)
        self.assertEqual([r.revision for r in self.store.memory_revisions(memory.id, "acme")], [1, 2])
        restored = self.store.memory_restore(memory.id, "acme", 1, "u1")
        self.assertEqual((restored.body, restored.revision), ("A 客户", 3))
        with self.assertRaises(ValueError):
            self.store.memory_delete(policy.id, "acme", "u1")
        self.assertTrue(self.store.memory_delete(memory.id, "acme", "u1"))

        tree = self.store.tag_tree_create("team", "acme", "状态")
        root = self.store.tag_node_add(tree.id, "待办")
        leaf = self.store.tag_node_add(tree.id, "进行中", root.id)
        task = self.store.enqueue("t", "p", owner="u1", scope_kind="team", scope_id="acme")
        self.assertIsNotNone(self.store.get_for_user(task.id, "u1"))
        self.assertIsNone(self.store.get_for_user(task.id, "u2"))
        self.store.add_team_member("acme", "u2")
        self.assertIsNotNone(self.store.get_for_user(task.id, "u2"))
        self.store.set_task_tag_path(task.id, "u1", tree.id, [root.id, leaf.id])
        self.assertEqual([n.id for n in self.store.task_tag_path(task.id, tree.id)], [root.id, leaf.id])
        self.assertEqual([n.name for n in self.store.task_tags(task.id)], ["进行中"])
        edited = self.store.update_task(task.id, "u1", title="new", prompt="q", expected_revision=1)
        assert edited is not None and edited.revision == 2
        self.assertEqual(
            [(r.revision, r.title) for r in self.store.task_revisions(task.id, actor="u1")],
            [(1, "t"), (2, "new")],
        )
        with self.assertRaises(ValueError):
            self.store.update_task(task.id, "u1", title="stale", expected_revision=1)

    def test_claim_skips_rows_locked_by_another_worker(self) -> None:
        first = self.store.enqueue("one", "p", owner="u1")
        second = self.store.enqueue("two", "p", owner="u1")
        other = PostgresJobStore(self.dsn, max_attempts=2)
        try:
            with self.store._raw.transaction():
                with self.store._raw.cursor() as cur:
                    cur.execute(
                        "SELECT id FROM job WHERE status = 'queued' ORDER BY seq LIMIT 1 FOR UPDATE"
                    )
                    locked = str(cur.fetchone()["id"])
                    claimed = other.claim()
            assert claimed is not None
            self.assertNotEqual(claimed.id, locked)
            self.assertIn(claimed.id, {first.id, second.id})
            self.assertEqual(locked, first.id)
        finally:
            other.close()

    def test_copy_from_sqlite_into_empty_postgres(self) -> None:
        with tempfile.TemporaryDirectory() as where:
            source_path = str(Path(where) / "jobs.sqlite3")
            source = SQLiteJobStore(source_path, max_attempts=2)
            source.ensure_team("eng", "Eng")
            source.add_team_member("eng", "u1")
            source.set_policy("eng", "团队策略", "u1")
            memory = source.memory_put("eng", "笔记", "正文", "u1")
            tree = source.tag_tree_create("team", "eng", "状态")
            node = source.tag_node_add(tree.id, "待办")
            task = source.enqueue("任务", "指令", owner="u1", scope_kind="team", scope_id="eng")
            source.update_task(task.id, "u1", title="任务2")
            source.set_task_tag(task.id, "u1", node.id)
            personal = source.enqueue("个人", "指令", owner="u1")
            source.claim()
            source.close()
            counts = copy_sqlite_to_postgres(source_path, self.dsn)
            self.assertEqual(counts["job"], 2)
            self.assertEqual(counts["team"], 1)
            self.assertEqual(counts["team_memory"], 2)
            self.assertEqual(counts["job_revision"], 3)
            copied = PostgresJobStore(self.dsn, max_attempts=2)
            try:
                self.assertEqual(copied.get(task.id).title, "任务2")
                self.assertEqual(copied.get(task.id).status, "running")
                self.assertEqual(copied.get(personal.id).status, "queued")
                self.assertEqual(copied.get_policy("eng").body, "团队策略")
                self.assertEqual(copied.memory_get(memory.id, "eng").body, "正文")
                self.assertEqual([n.name for n in copied.task_tags(task.id)], ["待办"])
                self.assertEqual([n.name for n in copied.task_tag_path(task.id, tree.id)], ["待办"])
                # revision sequence follows the copied max: a new edit gets id 4
                new_rev = copied.update_task(task.id, "u1", title="任务3", expected_revision=2)
                assert new_rev is not None and new_rev.revision == 3
                ids = [r.id for r in copied.task_revisions(task.id, actor="u1")]
                self.assertEqual(len(ids), 3)
                with self.assertRaises(ValueError):
                    copy_sqlite_to_postgres(source_path, self.dsn)
            finally:
                copied.close()

if __name__ == "__main__":
    unittest.main()
