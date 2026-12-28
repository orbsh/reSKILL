"""SQLite message feedback store for the rank extension (one row per message and user).

The schema keeps the feedback key as a `message_key` string internally; the rank contract passes
structured `FeedbackKey`s and this backend encodes them (`channel_id:message_id`) so an existing
SQLite file keeps working. A custom backend that stores feedback on the channel message row
implements the same contract directly against its own columns.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from reskill.rank import Feedback, FeedbackKey

__all__ = ["SQLiteRankStore"]


class SQLiteRankStore:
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

    @staticmethod
    def _encode(key: FeedbackKey) -> str:
        return f"{key.channel_id}:{key.message_id}"

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def load_many(
        self, keys: Sequence[FeedbackKey], user_id: str
    ) -> dict[FeedbackKey, Feedback]:
        wanted = list(keys)
        if not wanted:
            return {}
        encoded = {self._encode(key): key for key in wanted}
        placeholders = ",".join("?" for _ in encoded)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT message_key, vote, comment FROM feedback "
                f"WHERE user_id = ? AND message_key IN ({placeholders})",
                (user_id, *encoded),
            ).fetchall()
        out: dict[FeedbackKey, Feedback] = {}
        for row in rows:
            key = encoded.get(str(row["message_key"]))
            if key is not None:
                out[key] = Feedback(vote=str(row["vote"] or ""), comment=str(row["comment"] or ""))
        return out

    def _get(self, message_key: str, user_id: str) -> Feedback:
        with self._lock:
            row = self._conn.execute(
                "SELECT vote, comment FROM feedback WHERE message_key = ? AND user_id = ?",
                (message_key, user_id),
            ).fetchone()
        if row is None:
            return Feedback()
        return Feedback(vote=str(row["vote"] or ""), comment=str(row["comment"] or ""))

    def set_vote(self, key: FeedbackKey, user_id: str, vote: str) -> Feedback:
        """Toggle a vote: clicking the current direction clears it, another direction replaces it."""
        if vote not in ("up", "down"):
            raise ValueError(f"unknown vote: {vote!r}")
        encoded = self._encode(key)
        with self._lock:
            current = self._get(encoded, user_id)
            next_vote = "" if current.vote == vote else vote
            self._write(encoded, user_id, next_vote, current.comment)
            return Feedback(vote=next_vote, comment=current.comment)

    def set_comment(self, key: FeedbackKey, user_id: str, comment: str) -> Feedback:
        encoded = self._encode(key)
        with self._lock:
            current = self._get(encoded, user_id)
            text = comment.strip()
            self._write(encoded, user_id, current.vote, text)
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
