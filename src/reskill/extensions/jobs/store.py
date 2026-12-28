"""SQLite persistence for background jobs.

One row is one job: the card the board shows and the execution record the runner owns. The
connection is guarded by a lock; claim uses a transaction so two runners cannot run the same row.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

__all__ = ["Job", "SQLiteJobStore", "STATUSES"]

STATUSES = ("queued", "running", "done", "failed", "cancelled")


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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(row: sqlite3.Row) -> Job:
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
    )


class SQLiteJobStore:
    """The built-in job store; every operation opens through one locked connection."""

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
                " finished_at TEXT)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_status_created ON job(status, created_at, id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_owner_created ON job(owner, created_at)"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def enqueue(
        self,
        title: str,
        prompt: str,
        *,
        owner: str | None = None,
        origin_session: str | None = None,
        max_attempts: int | None = None,
        job_id: str | None = None,
    ) -> Job:
        job_id = job_id or uuid.uuid4().hex
        limit = self._default_max_attempts if max_attempts is None else max(1, int(max_attempts))
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO job (id, title, prompt, status, owner, origin_session,"
                " attempts, max_attempts, created_at)"
                " VALUES (?, ?, ?, 'queued', ?, ?, 0, ?, ?)",
                (job_id, title, prompt, owner, origin_session, limit, now),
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
    ) -> list[Job]:
        clauses: list[str] = []
        args: list[object] = []
        if owner is not None:
            clauses.append("owner = ?")
            args.append(owner)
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

    def claim(self) -> Job | None:
        """Take one queued job atomically and mark it running."""
        now = _now()
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT id FROM job WHERE status = 'queued' ORDER BY rowid ASC LIMIT 1"
                ).fetchone()
                if row is None:
                    self._conn.commit()
                    return None
                job_id = str(row["id"])
                self._conn.execute(
                    "UPDATE job SET status = 'running', attempts = attempts + 1,"
                    " started_at = ?, last_error = NULL"
                    " WHERE id = ? AND status = 'queued'",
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

    def cancel(self, job_id: str, owner: str | None = None) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            if owner is not None and row["owner"] != owner:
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
            if owner is not None and row["owner"] != owner:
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
