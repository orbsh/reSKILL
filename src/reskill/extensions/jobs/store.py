"""SQLite persistence for jobs and team-scoped text work (ADR 0010, ADR 0015).

One row is one task/job: the item the tree page shows and the execution record the runner owns.
A row has an explicit scope (`scope_kind` user|team, `scope_id` user/team id), an optional parent
for the task tree, tags from separately scoped tag forests, and append-only revisions for text
changes. The connection is guarded by a lock; claim uses a transaction.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - optional dependency (channel-postgres / memory-pg extra)
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]

__all__ = [
    "Job",
    "JobRevision",
    "PostgresJobStore",
    "SQLiteJobStore",
    "STATUSES",
    "TagNode",
    "TagTree",
    "Team",
    "TeamMemory",
    "TeamMemoryRevision",
    "DEFAULT_TASK_POLICY",
    "build_store",
    "copy_sqlite_to_postgres",
]

STATUSES = ("queued", "running", "done", "failed", "cancelled", "scheduled")
DEFAULT_TASK_POLICY = (
    "团队任务分类规则：\n"
    "- 关联到本团队 Gitea 项目的任务是团队任务。\n"
    "- 团队任务使用本团队自己的标签森林（tag-forest）分类。\n"
    "- 其他工作默认归为个人任务。\n"
)


@dataclass(frozen=True)
class Job:
    id: str
    title: str
    prompt: str
    status: str
    owner: str | None
    origin_session: str | None
    attempts: int
    max_attempts: int
    last_error: str | None
    result: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None
    scope_kind: str = "user"
    scope_id: str | None = None
    parent_id: str | None = None
    sort_order: int = 0
    channel_id: str | None = None
    revision: int = 1
    created_by: str | None = None
    importance: int = 0
    priority: int = 0
    scheduled_at: str | None = None


@dataclass(frozen=True)
class JobRevision:
    id: int
    job_id: str
    revision: int
    actor: str | None
    operation: str
    title: str
    prompt: str
    created_at: str


@dataclass(frozen=True)
class Team:
    id: str
    name: str
    created_at: str


@dataclass(frozen=True)
class TeamMemory:
    id: str
    team_id: str
    kind: str
    title: str
    body: str
    revision: int
    created_by: str | None
    updated_by: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class TeamMemoryRevision:
    id: int
    memory_id: str
    revision: int
    actor: str | None
    operation: str
    title: str
    body: str
    created_at: str


@dataclass(frozen=True)
class TagTree:
    id: str
    scope_kind: str
    scope_id: str
    name: str


@dataclass(frozen=True)
class TagNode:
    id: str
    tree_id: str
    parent_id: str | None
    name: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(row: sqlite3.Row) -> Job:
    keys = set(row.keys())
    return Job(
        id=str(row["id"]),
        title=str(row["title"]),
        prompt=str(row["prompt"]),
        status=str(row["status"]),
        owner=str(row["owner"]) if row["owner"] is not None else None,
        origin_session=(
            str(row["origin_session"]) if row["origin_session"] is not None else None
        ),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        last_error=str(row["last_error"]) if row["last_error"] is not None else None,
        result=str(row["result"]) if row["result"] is not None else None,
        created_at=str(row["created_at"]),
        started_at=str(row["started_at"]) if row["started_at"] is not None else None,
        finished_at=str(row["finished_at"]) if row["finished_at"] is not None else None,
        scope_kind=str(row["scope_kind"]) if "scope_kind" in keys and row["scope_kind"] else "user",
        scope_id=(
            str(row["scope_id"]) if "scope_id" in keys and row["scope_id"] is not None else None
        ),
        parent_id=(
            str(row["parent_id"]) if "parent_id" in keys and row["parent_id"] is not None else None
        ),
        sort_order=int(row["sort_order"]) if "sort_order" in keys and row["sort_order"] is not None else 0,
        channel_id=(
            str(row["channel_id"]) if "channel_id" in keys and row["channel_id"] is not None else None
        ),
        revision=int(row["revision"]) if "revision" in keys and row["revision"] is not None else 1,
        created_by=(
            str(row["created_by"]) if "created_by" in keys and row["created_by"] is not None else None
        ),
        importance=int(row["importance"]) if "importance" in keys and row["importance"] is not None else 0,
        priority=int(row["priority"]) if "priority" in keys and row["priority"] is not None else 0,
        scheduled_at=(
            str(row["scheduled_at"])
            if "scheduled_at" in keys and row["scheduled_at"] is not None
            else None
        ),
    )


def _memory_row(row: sqlite3.Row) -> TeamMemory:
    return TeamMemory(
        id=str(row["id"]),
        team_id=str(row["team_id"]),
        kind=str(row["kind"]),
        title=str(row["title"]),
        body=str(row["body"]),
        revision=int(row["revision"]),
        created_by=str(row["created_by"]) if row["created_by"] is not None else None,
        updated_by=str(row["updated_by"]) if row["updated_by"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _revision_row(row: sqlite3.Row) -> JobRevision:
    return JobRevision(
        id=int(row["id"]),
        job_id=str(row["job_id"]),
        revision=int(row["revision"]),
        actor=str(row["actor"]) if row["actor"] is not None else None,
        operation=str(row["operation"]),
        title=str(row["title"]),
        prompt=str(row["prompt"]),
        created_at=str(row["created_at"]),
    )


def _memory_revision_row(row: sqlite3.Row) -> TeamMemoryRevision:
    return TeamMemoryRevision(
        id=int(row["id"]),
        memory_id=str(row["memory_id"]),
        revision=int(row["revision"]),
        actor=str(row["actor"]) if row["actor"] is not None else None,
        operation=str(row["operation"]),
        title=str(row["title"]),
        body=str(row["body"]),
        created_at=str(row["created_at"]),
    )


class SQLiteJobStore:
    """Task, team-memory and tag-forest storage; every operation uses one locked connection."""

    def __init__(self, path: str, *, max_attempts: int = 2) -> None:
        target = Path(path)
        if target.parent and str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._path = str(target)
        self._default_max_attempts = max(1, int(max_attempts))
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS job ("
                " id TEXT PRIMARY KEY,"
                " title TEXT NOT NULL,"
                " prompt TEXT NOT NULL,"
                " status TEXT NOT NULL,"
                " owner TEXT,"
                " origin_session TEXT,"
                " attempts INTEGER NOT NULL DEFAULT 0,"
                " max_attempts INTEGER NOT NULL DEFAULT 2,"
                " last_error TEXT,"
                " result TEXT,"
                " created_at TEXT NOT NULL,"
                " started_at TEXT,"
                " finished_at TEXT,"
                " scope_kind TEXT NOT NULL DEFAULT 'user',"
                " scope_id TEXT,"
                " parent_id TEXT,"
                " sort_order INTEGER NOT NULL DEFAULT 0,"
                " channel_id TEXT,"
                " revision INTEGER NOT NULL DEFAULT 1,"
                " created_by TEXT,"
                " importance INTEGER NOT NULL DEFAULT 0,"
                " priority INTEGER NOT NULL DEFAULT 0,"
                " scheduled_at TEXT)"
            )
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(job)")}
            for name, ddl in (
                ("scope_kind", "TEXT NOT NULL DEFAULT 'user'"),
                ("scope_id", "TEXT"),
                ("parent_id", "TEXT"),
                ("sort_order", "INTEGER NOT NULL DEFAULT 0"),
                ("channel_id", "TEXT"),
                ("revision", "INTEGER NOT NULL DEFAULT 1"),
                ("created_by", "TEXT"),
                ("importance", "INTEGER NOT NULL DEFAULT 0"),
                ("priority", "INTEGER NOT NULL DEFAULT 0"),
                ("scheduled_at", "TEXT"),
                ("status", "TEXT NOT NULL DEFAULT 'queued'"),
            ):
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE job ADD COLUMN {name} {ddl}")
            # Existing jobs were personal: their owner is their scope and creator.
            self._conn.execute(
                "UPDATE job SET scope_id = owner WHERE scope_id IS NULL AND owner IS NOT NULL"
            )
            self._conn.execute(
                "UPDATE job SET created_by = owner WHERE created_by IS NULL AND owner IS NOT NULL"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_status_created ON job(status, created_at, id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_owner_created ON job(owner, created_at)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_scope_created ON job(scope_kind, scope_id, created_at)"
            )
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS team (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS team_member (
                    team_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'member',
                    joined_at TEXT NOT NULL,
                    PRIMARY KEY (team_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS team_member_user ON team_member(user_id, team_id);
                CREATE TABLE IF NOT EXISTS team_memory (
                    id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'note',
                    title TEXT NOT NULL,
                    body TEXT NOT NULL DEFAULT '',
                    revision INTEGER NOT NULL DEFAULT 1,
                    created_by TEXT,
                    updated_by TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS team_memory_team ON team_memory(team_id, kind, updated_at);
                CREATE TABLE IF NOT EXISTS team_memory_revision (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    actor TEXT,
                    operation TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS team_memory_revision_mem
                    ON team_memory_revision(memory_id, revision);
                CREATE TABLE IF NOT EXISTS job_revision (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    actor TEXT,
                    operation TEXT NOT NULL,
                    title TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS job_revision_job ON job_revision(job_id, revision);
                CREATE TABLE IF NOT EXISTS tag_tree (
                    id TEXT PRIMARY KEY,
                    scope_kind TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tag_node (
                    id TEXT PRIMARY KEY,
                    tree_id TEXT NOT NULL,
                    parent_id TEXT,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS tag_node_tree ON tag_node(tree_id, created_at);
                CREATE TABLE IF NOT EXISTS task_tag (
                    job_id TEXT NOT NULL,
                    tree_id TEXT NOT NULL,
                    tag_node_id TEXT NOT NULL,
                    PRIMARY KEY (job_id, tree_id)
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ---- task scope / access -------------------------------------------------

    def is_team_member(self, team_id: str, user_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM team_member WHERE team_id = ? AND user_id = ?",
                (team_id, user_id),
            ).fetchone()
        return row is not None

    def team_role(self, team_id: str, user_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT role FROM team_member WHERE team_id = ? AND user_id = ?",
                (team_id, user_id),
            ).fetchone()
        return str(row["role"]) if row is not None else None

    def _can_access(self, job: Job, user: str | None) -> bool:
        if not user:
            return False
        if job.scope_kind == "user":
            return job.scope_id == user
        if job.scope_kind == "team" and job.scope_id:
            return self.is_team_member(job.scope_id, user)
        return False

    def _validate_parent(self, parent_id: str | None, scope_kind: str, scope_id: str | None, job_id: str | None = None) -> None:
        if not parent_id:
            return
        if parent_id == job_id:
            raise ValueError("task cannot be its own parent")
        parent = self.get(parent_id)
        if parent is None:
            raise ValueError("parent task does not exist")
        if parent.scope_kind != scope_kind or parent.scope_id != scope_id:
            raise ValueError("parent task must be in the same scope")
        if job_id:
            seen = {job_id}
            current = parent
            while current is not None and current.parent_id:
                if current.parent_id in seen:
                    raise ValueError("parent would create a cycle")
                seen.add(current.parent_id)
                current = self.get(current.parent_id)

    # ---- jobs ----------------------------------------------------------------

    def enqueue(
        self,
        title: str,
        prompt: str,
        *,
        owner: str | None = None,
        origin_session: str | None = None,
        max_attempts: int | None = None,
        job_id: str | None = None,
        scope_kind: str = "user",
        scope_id: str | None = None,
        parent_id: str | None = None,
        sort_order: int = 0,
        channel_id: str | None = None,
        created_by: str | None = None,
        importance: int = 0,
        priority: int = 0,
        scheduled_at: str | None = None,
    ) -> Job:
        job_id = job_id or uuid.uuid4().hex
        if scope_kind not in ("user", "team"):
            raise ValueError("scope_kind must be user or team")
        if scope_kind == "user":
            scope_id = scope_id or owner
        else:
            if not scope_id:
                raise ValueError("team task needs a team scope")
            if not self.get_team(scope_id):
                raise ValueError("team does not exist")
        self._validate_parent(parent_id, scope_kind, scope_id, job_id)
        creator = created_by or owner
        limit = self._default_max_attempts if max_attempts is None else max(1, int(max_attempts))
        now = _now()
        status = "scheduled" if scheduled_at else "queued"
        with self._lock:
            self._conn.execute(
                "INSERT INTO job (id, title, prompt, status, owner, origin_session,"
                " attempts, max_attempts, created_at, scope_kind, scope_id, parent_id,"
                " sort_order, channel_id, revision, created_by, importance, priority, scheduled_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                (
                    job_id,
                    title,
                    prompt,
                    status,
                    owner,
                    origin_session,
                    limit,
                    now,
                    scope_kind,
                    scope_id,
                    parent_id,
                    int(sort_order),
                    channel_id,
                    creator,
                    max(0, min(5, int(importance))),
                    max(0, min(5, int(priority))),
                    scheduled_at,
                ),
            )
            self._conn.execute(
                "INSERT INTO job_revision (job_id, revision, actor, operation, title, prompt, created_at)"
                " VALUES (?, 1, ?, 'create', ?, ?, ?)",
                (job_id, creator, title, prompt, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
        return _row(row)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
        return _row(row) if row is not None else None

    def list(
        self,
        owner: str | None = None,
        *,
        statuses: tuple[str, ...] | list[str] | None = None,
        limit: int = 200,
        scope_kind: str | None = None,
        scope_id: str | None = None,
    ) -> list[Job]:
        clauses: list[str] = []
        args: list[object] = []
        if owner is not None:
            clauses.append("scope_kind = 'user' AND scope_id = ?")
            args.append(owner)
        if scope_kind is not None:
            clauses.append("scope_kind = ?")
            args.append(scope_kind)
        if scope_id is not None:
            clauses.append("scope_id = ?")
            args.append(scope_id)
        if statuses:
            marks = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({marks})")
            args.extend(statuses)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        args.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM job{where} ORDER BY created_at DESC, id DESC LIMIT ?", args
            ).fetchall()
        return [_row(row) for row in rows]

    def list_scope(
        self,
        scope_kind: str,
        scope_id: str,
        *,
        statuses: tuple[str, ...] | list[str] | None = None,
        limit: int = 500,
    ) -> list[Job]:
        return self.list(
            statuses=statuses,
            limit=limit,
            scope_kind=scope_kind,
            scope_id=scope_id,
        )

    def list_visible(self, user: str, *, team_id: str | None = None, limit: int = 500) -> list[Job]:
        """Personal tasks plus the teams this user belongs to (or one active team)."""
        scopes: list[tuple[str, str]] = [("user", user)]
        if team_id:
            if self.is_team_member(team_id, user):
                scopes.append(("team", team_id))
        else:
            scopes.extend(("team", team.id) for team in self.teams_for_user(user))
        jobs: list[Job] = []
        for kind, sid in scopes:
            jobs.extend(self.list_scope(kind, sid, limit=limit))
        jobs.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        return jobs[: max(1, int(limit))]

    def get_for_user(self, job_id: str, user: str | None) -> Job | None:
        job = self.get(job_id)
        if job is None or not self._can_access(job, user):
            return None
        return job

    def claim(self) -> Job | None:
        """Take one queued job atomically and mark it running."""
        now = _now()
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT id FROM job WHERE status = 'queued'"
                    " OR (status = 'scheduled' AND scheduled_at IS NOT NULL AND scheduled_at <= ?)"
                    " ORDER BY rowid ASC LIMIT 1",
                    (now,),
                ).fetchone()
                if row is None:
                    self._conn.commit()
                    return None
                job_id = str(row["id"])
                self._conn.execute(
                    "UPDATE job SET status = 'running', attempts = attempts + 1,"
                    " started_at = ?, last_error = NULL, scheduled_at = NULL"
                    " WHERE id = ? AND status IN ('queued', 'scheduled')",
                    (now, job_id),
                )
                self._conn.commit()
                after = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
                return _row(after) if after is not None else None
            except Exception:
                self._conn.rollback()
                raise

    def complete(self, job_id: str, result: str) -> Job | None:
        now = _now()
        with self._lock:
            self._conn.execute(
                "UPDATE job SET status = 'done', result = ?, last_error = NULL,"
                " finished_at = ? WHERE id = ?",
                (result, now, job_id),
            )
            self._conn.commit()
        return self.get(job_id)

    def fail(self, job_id: str, error: str) -> Job | None:
        """Record a failed attempt; retry while attempts remain, otherwise fail permanently."""
        now = _now()
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            attempts = int(row["attempts"])
            limit = int(row["max_attempts"])
            if attempts < limit:
                self._conn.execute(
                    "UPDATE job SET status = 'queued', last_error = ?, started_at = NULL"
                    " WHERE id = ?",
                    (error, job_id),
                )
            else:
                self._conn.execute(
                    "UPDATE job SET status = 'failed', last_error = ?, finished_at = ?"
                    " WHERE id = ?",
                    (error, now, job_id),
                )
            self._conn.commit()
        return self.get(job_id)

    def release(self, job_id: str) -> Job | None:
        """Return an interrupted running job to the queue (used on shutdown/cancel)."""
        now = _now()
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            if str(row["status"]) != "running":
                return _row(row)
            if int(row["attempts"]) < int(row["max_attempts"]):
                self._conn.execute(
                    "UPDATE job SET status = 'queued', started_at = NULL WHERE id = ?", (job_id,)
                )
            else:
                self._conn.execute(
                    "UPDATE job SET status = 'failed', finished_at = ?,"
                    " last_error = COALESCE(last_error, 'runner stopped') WHERE id = ?",
                    (now, job_id),
                )
            self._conn.commit()
        return self.get(job_id)

    def _can_manage(self, row: sqlite3.Row, actor: str) -> bool:
        kind = str(row["scope_kind"] or "user")
        scope_id = str(row["scope_id"] or row["owner"] or "")
        if kind == "team":
            return self.is_team_member(scope_id, actor)
        return scope_id == actor or str(row["owner"] or "") == actor

    def cancel(self, job_id: str, owner: str | None = None) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            if owner is not None and not self._can_manage(row, owner):
                return None
            if str(row["status"]) != "queued":
                return _row(row)
            self._conn.execute(
                "UPDATE job SET status = 'cancelled', finished_at = ? WHERE id = ?",
                (_now(), job_id),
            )
            self._conn.commit()
        return self.get(job_id)

    def retry(self, job_id: str, owner: str | None = None) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            if owner is not None and not self._can_manage(row, owner):
                return None
            if str(row["status"]) not in ("failed", "cancelled"):
                return _row(row)
            self._conn.execute(
                "UPDATE job SET status = 'queued', attempts = 0, last_error = NULL,"
                " result = NULL, started_at = NULL, finished_at = NULL WHERE id = ?",
                (job_id,),
            )
            self._conn.commit()
        return self.get(job_id)

    def set_rank(self, job_id: str, actor: str, axis: str, value: int) -> Job | None:
        """Set a rank axis (importance|priority) to 0..5; 0 clears the axis."""
        if axis not in ("importance", "priority"):
            raise ValueError("axis must be importance or priority")
        value = max(0, min(5, int(value)))
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None or not self._can_manage(row, actor):
                return None
            self._conn.execute(f"UPDATE job SET {axis} = ? WHERE id = ?", (value, job_id))
            self._conn.commit()
        return self.get(job_id)

    def set_scheduled(self, job_id: str, actor: str, scheduled_at: str | None) -> Job | None:
        """Schedule (pin) a queued task for a later time, or return it to the queue."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None or not self._can_manage(row, actor):
                return None
            status = str(row["status"])
            if status not in ("queued", "scheduled"):
                return _row(row)
            next_status = "scheduled" if scheduled_at else "queued"
            self._conn.execute(
                "UPDATE job SET status = ?, scheduled_at = ? WHERE id = ?",
                (next_status, scheduled_at, job_id),
            )
            self._conn.commit()
        return self.get(job_id)

    def recover_running(self) -> int:
        """On startup, put interrupted running jobs back in play or fail exhausted ones."""
        now = _now()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, attempts, max_attempts FROM job WHERE status = 'running'"
            ).fetchall()
            for row in rows:
                job_id = str(row["id"])
                if int(row["attempts"]) < int(row["max_attempts"]):
                    self._conn.execute(
                        "UPDATE job SET status = 'queued', started_at = NULL WHERE id = ?",
                        (job_id,),
                    )
                else:
                    self._conn.execute(
                        "UPDATE job SET status = 'failed', finished_at = ?,"
                        " last_error = 'runner restarted while running' WHERE id = ?",
                        (now, job_id),
                    )
            self._conn.commit()
        return len(rows)

    def set_channel(self, job_id: str, channel_id: str) -> Job | None:
        with self._lock:
            self._conn.execute(
                "UPDATE job SET channel_id = ? WHERE id = ?", (channel_id, job_id)
            )
            self._conn.commit()
        return self.get(job_id)

    def update_task(
        self,
        job_id: str,
        actor: str,
        *,
        title: str | None = None,
        prompt: str | None = None,
        expected_revision: int | None = None,
    ) -> Job | None:
        """Edit a task's text fields; writes an append-only revision and checks access."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None or not self._can_manage(row, actor):
                return None
            current_revision = int(row["revision"] or 1)
            if expected_revision is not None and current_revision != int(expected_revision):
                raise ValueError("revision conflict")
            new_title = str(row["title"]) if title is None else title
            new_prompt = str(row["prompt"]) if prompt is None else prompt
            if not new_title.strip() or not new_prompt.strip():
                raise ValueError("title and prompt cannot be empty")
            revision = current_revision + 1
            now = _now()
            self._conn.execute(
                "UPDATE job SET title = ?, prompt = ?, revision = ? WHERE id = ?",
                (new_title, new_prompt, revision, job_id),
            )
            self._conn.execute(
                "INSERT INTO job_revision (job_id, revision, actor, operation, title, prompt, created_at)"
                " VALUES (?, ?, ?, 'update', ?, ?, ?)",
                (job_id, revision, actor, new_title, new_prompt, now),
            )
            self._conn.commit()
        return self.get(job_id)

    def set_parent(self, job_id: str, actor: str, parent_id: str | None) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None or not self._can_manage(row, actor):
                return None
            self._validate_parent(
                parent_id, str(row["scope_kind"] or "user"), row["scope_id"], job_id
            )
            revision = int(row["revision"] or 1) + 1
            now = _now()
            self._conn.execute(
                "UPDATE job SET parent_id = ?, revision = ? WHERE id = ?",
                (parent_id, revision, job_id),
            )
            self._conn.execute(
                "INSERT INTO job_revision (job_id, revision, actor, operation, title, prompt, created_at)"
                " VALUES (?, ?, ?, 'move', ?, ?, ?)",
                (job_id, revision, actor, str(row["title"]), str(row["prompt"]), now),
            )
            self._conn.commit()
        return self.get(job_id)

    def task_revisions(self, job_id: str, actor: str | None = None) -> list[JobRevision]:
        with self._lock:
            job = self.get(job_id)
            if job is None or (actor is not None and not self._can_access(job, actor)):
                return []
            rows = self._conn.execute(
                "SELECT * FROM job_revision WHERE job_id = ? ORDER BY revision, id", (job_id,)
            ).fetchall()
        return [_revision_row(row) for row in rows]

    # ---- teams and team memory ----------------------------------------------

    def ensure_team(self, team_id: str, name: str | None = None) -> Team:
        now = _now()
        with self._lock:
            existing = self._conn.execute("SELECT * FROM team WHERE id = ?", (team_id,)).fetchone()
            if existing is None:
                self._conn.execute(
                    "INSERT INTO team (id, name, created_at) VALUES (?, ?, ?)",
                    (team_id, name or team_id, now),
                )
            # A team always owns one task-classification policy memory document.
            policy = self._conn.execute(
                "SELECT id FROM team_memory WHERE team_id = ? AND kind = 'task_policy'",
                (team_id,),
            ).fetchone()
            if policy is None:
                memory_id = uuid.uuid4().hex
                self._conn.execute(
                    "INSERT INTO team_memory (id, team_id, kind, title, body, revision,"
                    " created_by, updated_by, created_at, updated_at)"
                    " VALUES (?, ?, 'task_policy', ?, ?, 1, ?, ?, ?, ?)",
                    (
                        memory_id,
                        team_id,
                        "任务归属与分类规则",
                        DEFAULT_TASK_POLICY,
                        name or team_id,
                        name or team_id,
                        now,
                        now,
                    ),
                )
                self._conn.execute(
                    "INSERT INTO team_memory_revision (memory_id, revision, actor, operation,"
                    " title, body, created_at) VALUES (?, 1, ?, 'create', ?, ?, ?)",
                    (memory_id, name or team_id, "任务归属与分类规则", DEFAULT_TASK_POLICY, now),
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM team WHERE id = ?", (team_id,)).fetchone()
        return Team(id=str(row["id"]), name=str(row["name"]), created_at=str(row["created_at"]))

    def get_team(self, team_id: str) -> Team | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM team WHERE id = ?", (team_id,)).fetchone()
        if row is None:
            return None
        return Team(id=str(row["id"]), name=str(row["name"]), created_at=str(row["created_at"]))

    def add_team_member(self, team_id: str, user_id: str, role: str = "member") -> None:
        if not self.get_team(team_id):
            raise ValueError("team does not exist")
        with self._lock:
            self._conn.execute(
                "INSERT INTO team_member (team_id, user_id, role, joined_at)"
                " VALUES (?, ?, ?, ?) ON CONFLICT(team_id, user_id) DO UPDATE SET role = excluded.role",
                (team_id, user_id, role, _now()),
            )
            self._conn.commit()

    def remove_team_member(self, team_id: str, user_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM team_member WHERE team_id = ? AND user_id = ?", (team_id, user_id)
            )
            self._conn.commit()

    def team_members(self, team_id: str) -> list[dict[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, role FROM team_member WHERE team_id = ? ORDER BY joined_at, user_id",
                (team_id,),
            ).fetchall()
        return [{"user_id": str(row["user_id"]), "role": str(row["role"])} for row in rows]

    def teams_for_user(self, user_id: str) -> list[Team]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT t.* FROM team t JOIN team_member m ON m.team_id = t.id"
                " WHERE m.user_id = ? ORDER BY t.name, t.id",
                (user_id,),
            ).fetchall()
        return [
            Team(id=str(row["id"]), name=str(row["name"]), created_at=str(row["created_at"]))
            for row in rows
        ]

    def get_policy(self, team_id: str) -> TeamMemory | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM team_memory WHERE team_id = ? AND kind = 'task_policy'"
                " ORDER BY updated_at DESC LIMIT 1",
                (team_id,),
            ).fetchone()
        return _memory_row(row) if row is not None else None

    def set_policy(self, team_id: str, body: str, actor: str) -> TeamMemory:
        self.ensure_team(team_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM team_memory WHERE team_id = ? AND kind = 'task_policy'"
                " ORDER BY updated_at DESC LIMIT 1",
                (team_id,),
            ).fetchone()
            now = _now()
            memory_id = str(row["id"]) if row is not None else uuid.uuid4().hex
            revision = int(row["revision"]) + 1 if row is not None else 1
            if row is None:
                self._conn.execute(
                    "INSERT INTO team_memory (id, team_id, kind, title, body, revision,"
                    " created_by, updated_by, created_at, updated_at)"
                    " VALUES (?, ?, 'task_policy', ?, ?, ?, ?, ?, ?, ?)",
                    (memory_id, team_id, "任务归属与分类规则", body, revision, actor, actor, now, now),
                )
            else:
                self._conn.execute(
                    "UPDATE team_memory SET body = ?, revision = ?, updated_by = ?, updated_at = ?"
                    " WHERE id = ?",
                    (body, revision, actor, now, memory_id),
                )
            self._conn.execute(
                "INSERT INTO team_memory_revision (memory_id, revision, actor, operation,"
                " title, body, created_at) VALUES (?, ?, ?, 'update', ?, ?, ?)",
                (
                    memory_id,
                    revision,
                    actor,
                    "任务归属与分类规则",
                    body,
                    now,
                ),
            )
            self._conn.commit()
            saved = self._conn.execute("SELECT * FROM team_memory WHERE id = ?", (memory_id,)).fetchone()
        return _memory_row(saved)

    def memory_list(self, team_id: str, kind: str | None = None) -> list[TeamMemory]:
        clauses = ["team_id = ?"]
        args: list[object] = [team_id]
        if kind is not None:
            clauses.append("kind = ?")
            args.append(kind)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM team_memory WHERE {' AND '.join(clauses)}"
                " ORDER BY updated_at DESC, id DESC",
                args,
            ).fetchall()
        return [_memory_row(row) for row in rows]

    def memory_get(self, memory_id: str, team_id: str | None = None) -> TeamMemory | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM team_memory WHERE id = ?", (memory_id,)).fetchone()
        if row is None:
            return None
        memory = _memory_row(row)
        if team_id is not None and memory.team_id != team_id:
            return None
        return memory

    def memory_put(
        self,
        team_id: str,
        title: str,
        body: str,
        actor: str,
        *,
        kind: str = "note",
        memory_id: str | None = None,
        expected_revision: int | None = None,
    ) -> TeamMemory:
        if not title.strip():
            raise ValueError("title cannot be empty")
        if not self.get_team(team_id):
            raise ValueError("team does not exist")
        if memory_id is not None:
            existing = self.memory_get(memory_id, team_id)
            if existing is None:
                raise ValueError("memory does not exist")
            if existing.kind == "task_policy" and kind != "task_policy":
                kind = "task_policy"
            if expected_revision is not None and existing.revision != int(expected_revision):
                raise ValueError("revision conflict")
            with self._lock:
                revision = existing.revision + 1
                now = _now()
                self._conn.execute(
                    "UPDATE team_memory SET kind = ?, title = ?, body = ?, revision = ?,"
                    " updated_by = ?, updated_at = ? WHERE id = ?",
                    (kind, title, body, revision, actor, now, memory_id),
                )
                self._conn.execute(
                    "INSERT INTO team_memory_revision (memory_id, revision, actor, operation,"
                    " title, body, created_at) VALUES (?, ?, ?, 'update', ?, ?, ?)",
                    (memory_id, revision, actor, title, body, now),
                )
                self._conn.commit()
                row = self._conn.execute("SELECT * FROM team_memory WHERE id = ?", (memory_id,)).fetchone()
            return _memory_row(row)
        memory_id = uuid.uuid4().hex
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO team_memory (id, team_id, kind, title, body, revision,"
                " created_by, updated_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                (memory_id, team_id, kind, title, body, actor, actor, now, now),
            )
            self._conn.execute(
                "INSERT INTO team_memory_revision (memory_id, revision, actor, operation,"
                " title, body, created_at) VALUES (?, 1, ?, 'create', ?, ?, ?)",
                (memory_id, actor, title, body, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM team_memory WHERE id = ?", (memory_id,)).fetchone()
        return _memory_row(row)

    def memory_delete(self, memory_id: str, team_id: str, actor: str) -> bool:
        memory = self.memory_get(memory_id, team_id)
        if memory is None:
            return False
        if memory.kind == "task_policy":
            raise ValueError("the task classification policy cannot be deleted")
        with self._lock:
            self._conn.execute("DELETE FROM team_memory WHERE id = ? AND team_id = ?", (memory_id, team_id))
            self._conn.commit()
        return True

    def memory_revisions(self, memory_id: str, team_id: str) -> list[TeamMemoryRevision]:
        memory = self.memory_get(memory_id, team_id)
        if memory is None:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM team_memory_revision WHERE memory_id = ? ORDER BY revision, id",
                (memory_id,),
            ).fetchall()
        return [_memory_revision_row(row) for row in rows]

    def memory_restore(self, memory_id: str, team_id: str, revision: int, actor: str) -> TeamMemory:
        memory = self.memory_get(memory_id, team_id)
        if memory is None:
            raise ValueError("memory does not exist")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM team_memory_revision WHERE memory_id = ? AND revision = ?",
                (memory_id, int(revision)),
            ).fetchone()
        if row is None:
            raise ValueError("revision does not exist")
        return self.memory_put(
            team_id, str(row["title"]), str(row["body"]), actor, kind=memory.kind, memory_id=memory_id
        )

    # ---- tag forest ----------------------------------------------------------

    def tag_tree_create(self, scope_kind: str, scope_id: str, name: str) -> TagTree:
        if scope_kind not in ("user", "team"):
            raise ValueError("scope_kind must be user or team")
        if not name.strip():
            raise ValueError("tag tree name cannot be empty")
        tree_id = uuid.uuid4().hex
        with self._lock:
            self._conn.execute(
                "INSERT INTO tag_tree (id, scope_kind, scope_id, name, created_at) VALUES (?, ?, ?, ?, ?)",
                (tree_id, scope_kind, scope_id, name.strip(), _now()),
            )
            self._conn.commit()
        return TagTree(id=tree_id, scope_kind=scope_kind, scope_id=scope_id, name=name.strip())

    def tag_node_add(self, tree_id: str, name: str, parent_id: str | None = None) -> TagNode:
        if not name.strip():
            raise ValueError("tag name cannot be empty")
        with self._lock:
            tree = self._conn.execute("SELECT * FROM tag_tree WHERE id = ?", (tree_id,)).fetchone()
            if tree is None:
                raise ValueError("tag tree does not exist")
            if parent_id:
                parent = self._conn.execute("SELECT * FROM tag_node WHERE id = ?", (parent_id,)).fetchone()
                if parent is None or str(parent["tree_id"]) != tree_id:
                    raise ValueError("parent tag is not in this tree")
            node_id = uuid.uuid4().hex
            self._conn.execute(
                "INSERT INTO tag_node (id, tree_id, parent_id, name, created_at) VALUES (?, ?, ?, ?, ?)",
                (node_id, tree_id, parent_id, name.strip(), _now()),
            )
            self._conn.commit()
        return TagNode(id=node_id, tree_id=tree_id, parent_id=parent_id, name=name.strip())

    def tag_trees(self, scope_kind: str, scope_id: str) -> list[TagTree]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tag_tree WHERE scope_kind = ? AND scope_id = ? ORDER BY name, id",
                (scope_kind, scope_id),
            ).fetchall()
        return [
            TagTree(
                id=str(row["id"]),
                scope_kind=str(row["scope_kind"]),
                scope_id=str(row["scope_id"]),
                name=str(row["name"]),
            )
            for row in rows
        ]

    def tag_nodes(self, tree_id: str) -> list[TagNode]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tag_node WHERE tree_id = ? ORDER BY created_at, id", (tree_id,)
            ).fetchall()
        return [
            TagNode(
                id=str(row["id"]),
                tree_id=str(row["tree_id"]),
                parent_id=str(row["parent_id"]) if row["parent_id"] is not None else None,
                name=str(row["name"]),
            )
            for row in rows
        ]

    def set_task_tag(self, job_id: str, actor: str, tag_node_id: str) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None or not self._can_manage(row, actor):
                return None
            node = self._conn.execute("SELECT * FROM tag_node WHERE id = ?", (tag_node_id,)).fetchone()
            if node is None:
                raise ValueError("tag node does not exist")
            tree = self._conn.execute(
                "SELECT * FROM tag_tree WHERE id = ?", (str(node["tree_id"]),)
            ).fetchone()
            if tree is None or (str(tree["scope_kind"]), str(tree["scope_id"])) != (
                str(row["scope_kind"] or "user"),
                str(row["scope_id"] or row["owner"] or ""),
            ):
                raise ValueError("tag tree is outside the task scope")
            self._conn.execute(
                "INSERT INTO task_tag (job_id, tree_id, tag_node_id) VALUES (?, ?, ?)"
                " ON CONFLICT(job_id, tree_id) DO UPDATE SET tag_node_id = excluded.tag_node_id",
                (job_id, str(node["tree_id"]), tag_node_id),
            )
            self._conn.commit()
        return self.get(job_id)

    def set_task_tag_path(
        self, job_id: str, actor: str, tree_id: str, path_ids: list[str]
    ) -> Job | None:
        """Set a task's tag in one tree to a node path, or clear it when the path is empty."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None or not self._can_manage(row, actor):
                return None
            tree = self._conn.execute("SELECT * FROM tag_tree WHERE id = ?", (tree_id,)).fetchone()
            scope = (
                str(row["scope_kind"] or "user"),
                str(row["scope_id"] or row["owner"] or ""),
            )
            if tree is None or (str(tree["scope_kind"]), str(tree["scope_id"])) != scope:
                raise ValueError("tag tree is outside the task scope")
            if not path_ids:
                self._conn.execute(
                    "DELETE FROM task_tag WHERE job_id = ? AND tree_id = ?", (job_id, tree_id)
                )
                self._conn.commit()
                return self.get(job_id)
            parent: str | None = None
            last: str | None = None
            for node_id in path_ids:
                node = self._conn.execute(
                    "SELECT * FROM tag_node WHERE id = ? AND tree_id = ?", (node_id, tree_id)
                ).fetchone()
                if node is None:
                    raise ValueError("tag path is invalid")
                node_parent = str(node["parent_id"]) if node["parent_id"] is not None else None
                if node_parent != parent:
                    raise ValueError("tag path is not connected")
                parent = node_id
                last = node_id
            self._conn.execute(
                "INSERT INTO task_tag (job_id, tree_id, tag_node_id) VALUES (?, ?, ?)"
                " ON CONFLICT(job_id, tree_id) DO UPDATE SET tag_node_id = excluded.tag_node_id",
                (job_id, tree_id, last),
            )
            self._conn.commit()
        return self.get(job_id)

    def task_tag_path(self, job_id: str, tree_id: str) -> list[TagNode]:
        """The tag path (root..leaf) a task has in one tree, or [] when unset."""
        with self._lock:
            row = self._conn.execute(
                "SELECT tag_node_id FROM task_tag WHERE job_id = ? AND tree_id = ?", (job_id, tree_id)
            ).fetchone()
            if row is None:
                return []
            path: list[TagNode] = []
            node_id = str(row["tag_node_id"])
            seen: set[str] = set()
            while node_id and node_id not in seen:
                seen.add(node_id)
                n = self._conn.execute("SELECT * FROM tag_node WHERE id = ?", (node_id,)).fetchone()
                if n is None:
                    break
                path.append(
                    TagNode(
                        id=str(n["id"]),
                        tree_id=str(n["tree_id"]),
                        parent_id=str(n["parent_id"]) if n["parent_id"] is not None else None,
                        name=str(n["name"]),
                    )
                )
                node_id = str(n["parent_id"]) if n["parent_id"] is not None else ""
            path.reverse()
        return path

    def task_tags(self, job_id: str) -> list[TagNode]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT n.* FROM task_tag t JOIN tag_node n ON n.id = t.tag_node_id"
                " WHERE t.job_id = ? ORDER BY n.name, n.id",
                (job_id,),
            ).fetchall()
        return [
            TagNode(
                id=str(row["id"]),
                tree_id=str(row["tree_id"]),
                parent_id=str(row["parent_id"]) if row["parent_id"] is not None else None,
                name=str(row["name"]),
            )
            for row in rows
        ]

# ---- PostgreSQL peer store ----------------------------------------------------

_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS job (
    id TEXT PRIMARY KEY,
    seq BIGSERIAL NOT NULL,
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL,
    owner TEXT,
    origin_session TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    last_error TEXT,
    result TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    scope_kind TEXT NOT NULL DEFAULT 'user',
    scope_id TEXT,
    parent_id TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    channel_id TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_by TEXT,
    importance INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    scheduled_at TEXT
);
CREATE INDEX IF NOT EXISTS job_status_created ON job(status, created_at, id);
CREATE INDEX IF NOT EXISTS job_owner_created ON job(owner, created_at);
CREATE INDEX IF NOT EXISTS job_scope_created ON job(scope_kind, scope_id, created_at);
CREATE TABLE IF NOT EXISTS team (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS team_member (
    team_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    joined_at TEXT NOT NULL,
    PRIMARY KEY (team_id, user_id)
);
CREATE INDEX IF NOT EXISTS team_member_user ON team_member(user_id, team_id);
CREATE TABLE IF NOT EXISTS team_memory (
    id TEXT PRIMARY KEY,
    team_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    created_by TEXT,
    updated_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS team_memory_team ON team_memory(team_id, kind, updated_at);
CREATE TABLE IF NOT EXISTS team_memory_revision (
    id BIGSERIAL PRIMARY KEY,
    memory_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    actor TEXT,
    operation TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS team_memory_revision_mem ON team_memory_revision(memory_id, revision);
CREATE TABLE IF NOT EXISTS job_revision (
    id BIGSERIAL PRIMARY KEY,
    job_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    actor TEXT,
    operation TEXT NOT NULL,
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS job_revision_job ON job_revision(job_id, revision);
CREATE TABLE IF NOT EXISTS tag_tree (
    id TEXT PRIMARY KEY,
    scope_kind TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tag_node (
    id TEXT PRIMARY KEY,
    tree_id TEXT NOT NULL,
    parent_id TEXT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tag_node_tree ON tag_node(tree_id, created_at);
CREATE TABLE IF NOT EXISTS task_tag (
    job_id TEXT NOT NULL,
    tree_id TEXT NOT NULL,
    tag_node_id TEXT NOT NULL,
    PRIMARY KEY (job_id, tree_id)
);
"""


def _pg_sql(sql: str) -> str:
    """Convert the store's qmark placeholders for psycopg (no SQL string in this module has `?`)."""
    return sql.replace("?", "%s")


class _PgCursor:
    """``fetchone`` / ``fetchall`` over psycopg's cursor; dict rows come from ``dict_row``."""

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    def fetchone(self) -> Any:
        return self._cursor.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cursor.fetchall()

    def __iter__(self) -> Any:
        return iter(self._cursor)

    def close(self) -> None:
        self._cursor.close()


class _PgConnection:
    """sqlite3-shaped facade: qmark placeholders, explicit ``commit``/``rollback``, dict rows.

    The shared store methods were written for the SQLite connection surface. A write opens a
    transaction (``BEGIN``) the first time it runs; reads outside a transaction stay autocommit
    and reads inside one see the uncommitted writes; ``commit``/``rollback`` close it. This keeps
    multi-statement methods (enqueue, update_task, memory_put, ensure_team) atomic on PostgreSQL
    without duplicating their bodies.
    """

    def __init__(self, raw: Any) -> None:
        self.raw = raw
        self._in_tx = False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _PgCursor:
        verb = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        try:
            if verb not in ("SELECT", "PRAGMA") and not self._in_tx:
                self.raw.execute("BEGIN")
                self._in_tx = True
            cursor = self.raw.cursor()
            if params:
                cursor.execute(_pg_sql(sql), tuple(params))
            else:
                cursor.execute(_pg_sql(sql))
            return _PgCursor(cursor)
        except Exception:
            self.rollback()
            raise

    def commit(self) -> None:
        if self._in_tx:
            self.raw.execute("COMMIT")
            self._in_tx = False

    def rollback(self) -> None:
        if self._in_tx:
            try:
                self.raw.execute("ROLLBACK")
            finally:
                self._in_tx = False

    def close(self) -> None:
        self.rollback()
        self.raw.close()


class PostgresJobStore(SQLiteJobStore):
    """PostgreSQL peer of :class:`SQLiteJobStore` (ADR 0015 stage 2).

    Same task, team memory, tag forest and revision contract. The schema is created on init;
    claim locks one queued row with ``FOR UPDATE SKIP LOCKED`` so several workers can poll the same
    table without colliding. SQLite remains the default local backend.
    """

    def __init__(self, dsn: str, *, max_attempts: int = 2) -> None:
        if psycopg is None:  # pragma: no cover - depends on optional extra
            raise RuntimeError(
                "jobs.backend = 'postgres' requires psycopg; install reskill[channel-postgres]"
            )
        if not dsn:
            raise ValueError("jobs.backend = 'postgres' needs jobs.dsn")
        self._lock = threading.RLock()
        self._dsn = dsn
        self._default_max_attempts = max(1, int(max_attempts))
        self._raw = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        self._conn = _PgConnection(self._raw)
        with self._lock:
            cursor = self._raw.cursor()
            try:
                for statement in _PG_SCHEMA.split(";"):
                    if statement.strip():
                        cursor.execute(statement)
            finally:
                cursor.close()

    def claim(self) -> Job | None:
        now = _now()
        with self._lock:
            with self._raw.transaction():
                with self._raw.cursor() as cursor:
                    cursor.execute(
                        "SELECT id FROM job WHERE status = 'queued'"
                        " OR (status = 'scheduled' AND scheduled_at IS NOT NULL AND scheduled_at <= %s)"
                        " ORDER BY seq ASC LIMIT 1 FOR UPDATE SKIP LOCKED",
                        (now,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        return None
                    job_id = str(row["id"])
                    cursor.execute(
                        "UPDATE job SET status = 'running', attempts = attempts + 1,"
                        " started_at = %s, last_error = NULL, scheduled_at = NULL"
                        " WHERE id = %s AND status IN ('queued', 'scheduled')",
                        (now, job_id),
                    )
                    cursor.execute("SELECT * FROM job WHERE id = %s", (job_id,))
                    after = cursor.fetchone()
            return _row(after) if after is not None else None


def build_store(
    backend: str, database: str, dsn: str = "", *, max_attempts: int = 2
) -> SQLiteJobStore:
    """Build the configured task store: ``sqlite`` (default) or ``postgres``."""
    if backend == "sqlite":
        return SQLiteJobStore(database, max_attempts=max_attempts)
    if backend == "postgres":
        return PostgresJobStore(dsn, max_attempts=max_attempts)
    raise ValueError(f"unknown jobs backend: {backend!r} (expected sqlite or postgres)")


def copy_sqlite_to_postgres(
    sqlite_path: str, dsn: str, *, max_attempts: int = 2
) -> dict[str, int]:
    """Copy all job/team/memory/tag rows from a SQLite jobs store into an empty PostgreSQL one.

    The destination must be empty (the tool never merges or overwrites); rows keep their ids and
    timestamps, revision ids are preserved and their sequences advanced. Returns written counts
    per table. Prefer copying while the runner is stopped; the SQLite source is read in one
    transaction.
    """
    if psycopg is None:  # pragma: no cover
        raise RuntimeError("copy_sqlite_to_postgres requires psycopg")
    source = sqlite3.connect(sqlite_path)
    source.row_factory = sqlite3.Row
    target = PostgresJobStore(dsn, max_attempts=max_attempts)
    tables = (
        ("team", ("id", "name", "created_at")),
        ("team_member", ("team_id", "user_id", "role", "joined_at")),
        ("team_memory", (
            "id", "team_id", "kind", "title", "body", "revision",
            "created_by", "updated_by", "created_at", "updated_at",
        )),
        ("team_memory_revision", (
            "id", "memory_id", "revision", "actor", "operation", "title", "body", "created_at",
        )),
        ("tag_tree", ("id", "scope_kind", "scope_id", "name", "created_at")),
        ("tag_node", ("id", "tree_id", "parent_id", "name", "created_at")),
        ("job", (
            "id", "title", "prompt", "status", "owner", "origin_session", "attempts",
            "max_attempts", "last_error", "result", "created_at", "started_at", "finished_at",
            "scope_kind", "scope_id", "parent_id", "sort_order", "channel_id", "revision",
            "created_by", "importance", "priority", "scheduled_at",
        )),
        ("job_revision", (
            "id", "job_id", "revision", "actor", "operation", "title", "prompt", "created_at",
        )),
        ("task_tag", ("job_id", "tree_id", "tag_node_id")),
    )
    counts: dict[str, int] = {}
    try:
        with source:
            raw = target._raw
            with raw.cursor() as cursor:
                for table in ("job", "team", "team_memory", "tag_tree"):
                    cursor.execute(f"SELECT COUNT(*) AS n FROM {table}")
                    if int(cursor.fetchone()["n"]) > 0:
                        raise ValueError("destination jobs database is not empty")
            with raw.transaction():
                with raw.cursor() as cursor:
                    for table, columns in tables:
                        rows = source.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall()
                        if rows:
                            placeholders = ", ".join(["%s"] * len(columns))
                            sql = (
                                f"INSERT INTO {table} ({', '.join(columns)}) "
                                f"VALUES ({placeholders})"
                            )
                            cursor.executemany(
                                sql, [tuple(row[column] for column in columns) for row in rows]
                            )
                        counts[table] = len(rows)
                    for table in ("job_revision", "team_memory_revision"):
                        cursor.execute(f"SELECT MAX(id) AS top, COUNT(*) AS n FROM {table}")
                        row = cursor.fetchone()
                        if int(row["n"]) > 0:
                            cursor.execute(
                                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), %s, true)",
                                (int(row["top"]),),
                            )
        return counts
    finally:
        source.close()
        target.close()
