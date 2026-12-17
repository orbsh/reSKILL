"""Channel store implementations: SQLite by default, PostgreSQL by configuration.

Both backends use the same small contract from `reskill.channel`. SQLite needs no service and is
the local default; PostgreSQL is for deployments that already own a database. The extension only
builds the one selected in `[extension.channel]`; the chat page never sees the difference.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reskill.channel import Channel, ChannelMessage

__all__ = ["PostgresChannelStore", "SQLiteChannelStore", "build_store"]

_TITLE_MAX_CHARS = 40


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _title(text: str, max_chars: int) -> str:
    """The first non-empty line, normalized and bounded; the first user message names the channel."""
    for line in text.splitlines():
        line = " ".join(line.split())
        if line:
            return line[:max_chars]
    return ""


def _stored_title(title: str, max_chars: int) -> str:
    """The database keeps an empty title until the first user message names the channel."""
    return "" if title == "新对话" else title[:max_chars]


class SQLiteChannelStore:
    """A file-backed channel store; every operation opens its own short-lived connection."""

    def __init__(self, path: str | Path, title_max_chars: int = _TITLE_MAX_CHARS) -> None:
        self.path = str(path)
        self.title_max_chars = title_max_chars
        self._lock = threading.Lock()
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _connection(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init(self) -> None:
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS channels (
                    id              text PRIMARY KEY,
                    user_id         text NOT NULL,
                    title           text NOT NULL DEFAULT '',
                    created_at      text NOT NULL,
                    last_message_at text
                );
                CREATE INDEX IF NOT EXISTS idx_channels_user
                    ON channels (user_id, COALESCE(last_message_at, created_at) DESC);
                CREATE TABLE IF NOT EXISTS channel_messages (
                    id          integer PRIMARY KEY AUTOINCREMENT,
                    channel_id  text NOT NULL,
                    user_id     text NOT NULL,
                    role        text NOT NULL,
                    content     text NOT NULL,
                    views       text NOT NULL DEFAULT '',
                    created_at  text NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_channel_messages_channel
                    ON channel_messages (channel_id, id);
                """
            )
            # A database created before `views` existed gets the column here; SQLite has no
            # `ADD COLUMN IF NOT EXISTS`, so the check is the migration.
            columns = {row[1] for row in conn.execute("PRAGMA table_info(channel_messages)")}
            if "views" not in columns:
                conn.execute(
                    "ALTER TABLE channel_messages ADD COLUMN views text NOT NULL DEFAULT ''"
                )

    def _row(self, row: sqlite3.Row) -> Channel:
        return Channel(id=row["id"], title=row["title"] or "新对话")

    def create(self, user_id: str, title: str = "新对话", *, channel_id: str | None = None) -> Channel:
        channel_id = channel_id or uuid.uuid4().hex
        with self._lock, self._connection() as conn:
            conn.execute(
                "INSERT INTO channels (id, user_id, title, created_at) VALUES (?, ?, ?, ?)",
                (channel_id, user_id, _stored_title(title, self.title_max_chars), _now()),
            )
        return Channel(id=channel_id, title=title[: self.title_max_chars])

    def ensure(self, user_id: str) -> Channel:
        """The most recently active channel; a channel with messages wins over a newer empty draft."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT id, title FROM channels WHERE user_id = ? "
                "ORDER BY (last_message_at IS NULL), "
                "COALESCE(last_message_at, created_at) DESC, id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
        return self._row(row) if row is not None else self.create(user_id)

    def list(self, user_id: str) -> list[Channel]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT id, title FROM channels WHERE user_id = ? "
                "ORDER BY COALESCE(last_message_at, created_at) DESC, id DESC",
                (user_id,),
            ).fetchall()
        return [self._row(row) for row in rows]

    def messages(
        self, channel_id: str, user_id: str, limit: int
    ) -> list[ChannelMessage]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT id, role, content, views FROM channel_messages "
                "WHERE channel_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
                (channel_id, user_id, max(1, int(limit))),
            ).fetchall()
        return [
            ChannelMessage(
                role=row["role"],
                content=row["content"],
                id=str(row["id"]),
                views=row["views"] or "",
            )
            for row in reversed(rows)
        ]

    def append(
        self, channel_id: str, user_id: str, role: str, content: str, views: str = ""
    ) -> None:
        now = _now()
        with self._lock, self._connection() as conn:
            owned = conn.execute(
                "SELECT title FROM channels WHERE id = ? AND user_id = ?",
                (channel_id, user_id),
            ).fetchone()
            if owned is None:
                raise ValueError("channel does not belong to this user")
            conn.execute(
                "INSERT INTO channel_messages (channel_id, user_id, role, content, views, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (channel_id, user_id, role, content, views or "", now),
            )
            title = owned["title"] or (_title(content, self.title_max_chars) if role == "user" else "")
            conn.execute(
                "UPDATE channels SET title = ?, last_message_at = ? WHERE id = ?",
                (title, now, channel_id),
            )

    def rename(self, channel_id: str, user_id: str, title: str) -> None:
        """Retitle an owned channel; an empty or default title leaves it unnamed (the list shows 新对话)."""
        with self._lock, self._connection() as conn:
            changed = conn.execute(
                "UPDATE channels SET title = ? WHERE id = ? AND user_id = ?",
                (_stored_title(title, self.title_max_chars), channel_id, user_id),
            ).rowcount
        if not changed:
            raise ValueError("channel does not belong to this user")

    def delete(self, channel_id: str, user_id: str) -> None:
        """Delete a channel and its messages. The messages go first: there is no cascade."""
        with self._lock, self._connection() as conn:
            owned = conn.execute(
                "SELECT 1 FROM channels WHERE id = ? AND user_id = ?", (channel_id, user_id)
            ).fetchone()
            if owned is None:
                raise ValueError("channel does not belong to this user")
            conn.execute(
                "DELETE FROM channel_messages WHERE channel_id = ? AND user_id = ?",
                (channel_id, user_id),
            )
            conn.execute(
                "DELETE FROM channels WHERE id = ? AND user_id = ?", (channel_id, user_id)
            )


class PostgresChannelStore:
    """The same contract on PostgreSQL; `psycopg` is imported only when this backend is selected."""

    def __init__(self, dsn: str, title_max_chars: int = _TITLE_MAX_CHARS) -> None:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - depends on deployment
            raise RuntimeError(
                "channel.backend = 'postgres' requires psycopg; install reskill[channel-postgres]"
            ) from exc
        self._psycopg = psycopg
        self._dict_row = dict_row
        self.dsn = dsn
        self.title_max_chars = title_max_chars
        self._init()

    def _execute(self, sql: str, params: tuple[Any, ...] = (), *, fetch: bool = False) -> list[Any]:
        with self._psycopg.connect(self.dsn, row_factory=self._dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall() if fetch and cur.description is not None else []
            conn.commit()
            return rows

    def _init(self) -> None:
        self._execute(
            """
            CREATE TABLE IF NOT EXISTS channels (
                id              text PRIMARY KEY,
                user_id         text NOT NULL,
                title           text NOT NULL DEFAULT '',
                created_at      timestamptz NOT NULL DEFAULT now(),
                last_message_at timestamptz
            );
            CREATE INDEX IF NOT EXISTS idx_channels_user
                ON channels (user_id, COALESCE(last_message_at, created_at) DESC);
            CREATE TABLE IF NOT EXISTS channel_messages (
                id          bigserial PRIMARY KEY,
                channel_id  text NOT NULL,
                user_id     text NOT NULL,
                role        text NOT NULL,
                content     text NOT NULL,
                views       text NOT NULL DEFAULT '',
                created_at  timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS idx_channel_messages_channel
                ON channel_messages (channel_id, id);
            ALTER TABLE channel_messages
                ADD COLUMN IF NOT EXISTS views text NOT NULL DEFAULT '';
            """
        )

    def _row(self, row: dict[str, Any]) -> Channel:
        return Channel(id=row["id"], title=row["title"] or "新对话")

    def create(self, user_id: str, title: str = "新对话", *, channel_id: str | None = None) -> Channel:
        channel_id = channel_id or uuid.uuid4().hex
        self._execute(
            "INSERT INTO channels (id, user_id, title) VALUES (%s, %s, %s)",
            (channel_id, user_id, _stored_title(title, self.title_max_chars)),
        )
        return Channel(id=channel_id, title=title[: self.title_max_chars])

    def ensure(self, user_id: str) -> Channel:
        rows = self._execute(
            "SELECT id, title FROM channels WHERE user_id = %s "
            "ORDER BY (last_message_at IS NULL), "
            "COALESCE(last_message_at, created_at) DESC, id DESC LIMIT 1",
            (user_id,),
            fetch=True,
        )
        return self._row(rows[0]) if rows else self.create(user_id)

    def list(self, user_id: str) -> list[Channel]:
        rows = self._execute(
            "SELECT id, title FROM channels WHERE user_id = %s "
            "ORDER BY COALESCE(last_message_at, created_at) DESC, id DESC",
            (user_id,),
            fetch=True,
        )
        return [self._row(row) for row in rows]

    def messages(
        self, channel_id: str, user_id: str, limit: int
    ) -> list[ChannelMessage]:
        rows = self._execute(
            "SELECT id, role, content, views FROM channel_messages "
            "WHERE channel_id = %s AND user_id = %s ORDER BY id DESC LIMIT %s",
            (channel_id, user_id, max(1, int(limit))),
            fetch=True,
        )
        return [
            ChannelMessage(
                role=row["role"],
                content=row["content"],
                id=str(row["id"]),
                views=row.get("views") or "",
            )
            for row in reversed(rows)
        ]

    def append(
        self, channel_id: str, user_id: str, role: str, content: str, views: str = ""
    ) -> None:
        rows = self._execute(
            "SELECT title FROM channels WHERE id = %s AND user_id = %s",
            (channel_id, user_id),
            fetch=True,
        )
        if not rows:
            raise ValueError("channel does not belong to this user")
        title = rows[0]["title"] or (_title(content, self.title_max_chars) if role == "user" else "")
        self._execute(
            "INSERT INTO channel_messages (channel_id, user_id, role, content, views) "
            "VALUES (%s, %s, %s, %s, %s)",
            (channel_id, user_id, role, content, views or ""),
        )
        self._execute(
            "UPDATE channels SET title = %s, last_message_at = now() WHERE id = %s",
            (title, channel_id),
        )

    def rename(self, channel_id: str, user_id: str, title: str) -> None:
        """Retitle an owned channel; `psycopg` has no rowcount here, so ownership is checked first."""
        owned = self._execute(
            "SELECT 1 FROM channels WHERE id = %s AND user_id = %s",
            (channel_id, user_id),
            fetch=True,
        )
        if not owned:
            raise ValueError("channel does not belong to this user")
        self._execute(
            "UPDATE channels SET title = %s WHERE id = %s AND user_id = %s",
            (_stored_title(title, self.title_max_chars), channel_id, user_id),
        )

    def delete(self, channel_id: str, user_id: str) -> None:
        """Delete a channel and its messages (two statements: the schema has no cascade)."""
        owned = self._execute(
            "SELECT 1 FROM channels WHERE id = %s AND user_id = %s",
            (channel_id, user_id),
            fetch=True,
        )
        if not owned:
            raise ValueError("channel does not belong to this user")
        self._execute(
            "DELETE FROM channel_messages WHERE channel_id = %s AND user_id = %s",
            (channel_id, user_id),
        )
        self._execute(
            "DELETE FROM channels WHERE id = %s AND user_id = %s", (channel_id, user_id)
        )


def build_store(backend: str, *, path: str, dsn: str, title_max_chars: int) -> Any:
    """Build the configured backend; PostgreSQL is selected explicitly, never by import luck."""
    if backend == "sqlite":
        return SQLiteChannelStore(path, title_max_chars)
    if backend == "postgres":
        if not dsn:
            raise ValueError("channel.backend = 'postgres' needs channel.dsn")
        return PostgresChannelStore(dsn, title_max_chars)
    raise ValueError(f"unknown channel backend: {backend!r} (expected sqlite or postgres)")
