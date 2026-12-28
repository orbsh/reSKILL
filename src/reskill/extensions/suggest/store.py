"""Stored next-step suggestions (one row per assistant message, newest row wins per session)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

__all__ = ["SuggestStore"]


class SuggestStore:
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
                "CREATE TABLE IF NOT EXISTS suggestions ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " message_key TEXT NOT NULL UNIQUE,"
                " session_id TEXT NOT NULL,"
                " message_id TEXT NOT NULL,"
                " texts TEXT NOT NULL,"
                " updated_at TEXT NOT NULL)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS suggestions_session ON suggestions(session_id, id)"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def save(
        self,
        message_key: str,
        session_id: str,
        message_id: str,
        texts: list[str],
    ) -> None:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        payload = json.dumps(list(texts), ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                "DELETE FROM suggestions WHERE message_key = ?", (message_key,)
            )
            self._conn.execute(
                "INSERT INTO suggestions (message_key, session_id, message_id, texts, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (message_key, session_id, message_id, payload, stamp),
            )
            self._conn.commit()

    def get(self, message_key: str) -> list[str] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT texts FROM suggestions WHERE message_key = ?", (message_key,)
            ).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(str(row["texts"]))
        except ValueError:
            return []
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if isinstance(item, str)]

    def latest_for_session(self, session_id: str) -> list[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT texts FROM suggestions WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if row is None:
            return []
        try:
            value = json.loads(str(row["texts"]))
        except ValueError:
            return []
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if isinstance(item, str)]
