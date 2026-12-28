"""Message feedback storage for the rank extension (one row per message and user).

A vote is ``up`` / ``down`` / empty (no vote); a comment is one short text per user and message.
The table lives in the extension's own SQLite file so the channel store contract stays untouched.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

__all__ = ["Feedback", "RankStore"]


@dataclass(frozen=True, slots=True)
class Feedback:
    vote: str = ""
    comment: str = ""


class RankStore:
    """Synchronous SQLite store with one locked connection (the page renders on worker threads)."""

    def __init__(self, path: str) -> None:
        target = Path(path)
        if target.parent and str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._path = str(target)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS feedback ("
                " message_key TEXT NOT NULL,"
                " user_id TEXT NOT NULL,"
                " vote TEXT NOT NULL DEFAULT '',"
                " comment TEXT NOT NULL DEFAULT '',"
                " updated_at TEXT NOT NULL,"
                " PRIMARY KEY (message_key, user_id))"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def get(self, message_key: str, user_id: str) -> Feedback:
        with self._lock:
            row = self._conn.execute(
                "SELECT vote, comment FROM feedback WHERE message_key = ? AND user_id = ?",
                (message_key, user_id),
            ).fetchone()
        if row is None:
            return Feedback()
        return Feedback(vote=str(row["vote"] or ""), comment=str(row["comment"] or ""))

    def set_vote(self, message_key: str, user_id: str, vote: str) -> Feedback:
        """Toggle a vote: clicking the current direction clears it, another direction replaces it."""
        if vote not in ("up", "down"):
            raise ValueError(f"unknown vote: {vote!r}")
        with self._lock:
            current = self.get(message_key, user_id)
            next_vote = "" if current.vote == vote else vote
            self._write(message_key, user_id, next_vote, current.comment)
            return Feedback(vote=next_vote, comment=current.comment)

    def set_comment(self, message_key: str, user_id: str, comment: str) -> Feedback:
        with self._lock:
            current = self.get(message_key, user_id)
            text = comment.strip()
            self._write(message_key, user_id, current.vote, text)
            return Feedback(vote=current.vote, comment=text)

    def _write(self, message_key: str, user_id: str, vote: str, comment: str) -> None:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._conn.execute(
            "INSERT INTO feedback (message_key, user_id, vote, comment, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(message_key, user_id) DO UPDATE SET "
            "vote = excluded.vote, comment = excluded.comment, updated_at = excluded.updated_at",
            (message_key, user_id, vote, comment, stamp),
        )
        self._conn.commit()
