"""Channel store implementations: SQLite by default, PostgreSQL by configuration.

Both backends use the same small contract from `reskill.channel`. SQLite needs no service and is
the local default; PostgreSQL is for deployments that already own a database. The extension only
builds the one selected in `[extension.channel]`; the chat page never sees the difference.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reskill.channel import Channel, ChannelMessage

__all__ = ["PostgresChannelStore", "SQLiteChannelStore", "build_store"]

_TITLE_MAX_CHARS = 40
# Read-through caches for the remote PostgreSQL backend: a page render asks for the same
# conversation's messages and sidebar more than once, and the sidebar is re-rendered on every
# route change. Local writes invalidate immediately; other instances show up within the TTL.
_MESSAGE_CACHE_SECONDS = 2.0
_SIDEBAR_CACHE_SECONDS = 30.0
_MAX_CACHED_USERS = 64
_MAX_CACHED_SIDEBAR_ROWS = 5000
_MAX_CACHED_MESSAGES = 64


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
                    kind            text NOT NULL DEFAULT 'chat',
                    task_id         text,
                    created_at      text NOT NULL,
                    last_message_at text
                );
                CREATE INDEX IF NOT EXISTS idx_channels_user
                    ON channels (user_id, COALESCE(last_message_at, created_at) DESC);
                CREATE TABLE IF NOT EXISTS channel_members (
                    channel_id  text NOT NULL,
                    user_id     text NOT NULL,
                    role        text NOT NULL DEFAULT 'member',
                    added_at    text NOT NULL,
                    PRIMARY KEY (channel_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_channel_members_user
                    ON channel_members (user_id, channel_id);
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
            channel_columns = {row[1] for row in conn.execute("PRAGMA table_info(channels)")}
            if "kind" not in channel_columns:
                conn.execute("ALTER TABLE channels ADD COLUMN kind text NOT NULL DEFAULT 'chat'")
            if "task_id" not in channel_columns:
                conn.execute("ALTER TABLE channels ADD COLUMN task_id text")
            # Older personal channels have no member row yet: the owner is the sole member.
            conn.execute(
                "INSERT OR IGNORE INTO channel_members (channel_id, user_id, role, added_at) "
                "SELECT id, user_id, 'owner', created_at FROM channels"
            )

    def _row(self, row: sqlite3.Row) -> Channel:
        return Channel(
            id=row["id"],
            title=row["title"] or "新对话",
            kind=row["kind"] or "chat",
            task_id=row["task_id"] if "task_id" in row.keys() else None,
        )

    def create(
        self,
        user_id: str,
        title: str = "新对话",
        *,
        channel_id: str | None = None,
        kind: str = "chat",
        task_id: str | None = None,
        members: list[str] | None = None,
    ) -> Channel:
        channel_id = channel_id or uuid.uuid4().hex
        now = _now()
        with self._lock, self._connection() as conn:
            conn.execute(
                "INSERT INTO channels (id, user_id, title, kind, task_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    channel_id,
                    user_id,
                    _stored_title(title, self.title_max_chars),
                    kind,
                    task_id,
                    now,
                ),
            )
            conn.execute(
                "INSERT OR IGNORE INTO channel_members (channel_id, user_id, role, added_at) "
                "VALUES (?, ?, 'owner', ?)",
                (channel_id, user_id, now),
            )
            for member in members or []:
                if member and member != user_id:
                    conn.execute(
                        "INSERT OR IGNORE INTO channel_members (channel_id, user_id, role, added_at) "
                        "VALUES (?, ?, 'member', ?)",
                        (channel_id, member, now),
                    )
        return Channel(
            id=channel_id,
            title=title[: self.title_max_chars],
            kind=kind,
            task_id=task_id,
        )

    def ensure(self, user_id: str) -> Channel:
        """The most recently active channel; a channel with messages wins over a newer empty draft."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT c.id, c.title, c.kind, c.task_id FROM channels c "
                "JOIN channel_members cm ON cm.channel_id = c.id AND cm.user_id = ? "
                "ORDER BY (c.kind = 'task'), (c.last_message_at IS NULL), "
                "COALESCE(c.last_message_at, c.created_at) DESC, c.id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
        return self._row(row) if row is not None else self.create(user_id)

    def list(self, user_id: str) -> list[Channel]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT c.id, c.title, c.kind, c.task_id FROM channels c "
                "JOIN channel_members cm ON cm.channel_id = c.id AND cm.user_id = ? "
                "ORDER BY COALESCE(c.last_message_at, c.created_at) DESC, c.id DESC",
                (user_id,),
            ).fetchall()
        return [self._row(row) for row in rows]

    def list_for_sidebar(self, user_id: str, selected: str | None) -> list[Channel]:
        """History rows: non-empty channels, task channels, and the selected empty draft."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT c.id, c.title, c.kind, c.task_id FROM channels c "
                "JOIN channel_members cm ON cm.channel_id = c.id AND cm.user_id = ? "
                "WHERE c.id = ? OR c.kind = 'task' OR EXISTS ("
                "SELECT 1 FROM channel_messages m WHERE m.channel_id = c.id) "
                "ORDER BY COALESCE(c.last_message_at, c.created_at) DESC, c.id DESC",
                (user_id, selected or ""),
            ).fetchall()
        return [self._row(row) for row in rows]

    def has_messages(self, channel_id: str, user_id: str) -> bool:
        with self._connection() as conn:
            member = conn.execute(
                "SELECT 1 FROM channel_members WHERE channel_id = ? AND user_id = ? LIMIT 1",
                (channel_id, user_id),
            ).fetchone()
            if member is None:
                return False
            row = conn.execute(
                "SELECT 1 FROM channel_messages WHERE channel_id = ? LIMIT 1",
                (channel_id,),
            ).fetchone()
        return row is not None

    def close(self) -> None:
        """Nothing to release for the short-lived SQLite connections."""
        return None

    def _is_member(self, conn: sqlite3.Connection, channel_id: str, user_id: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM channel_members WHERE channel_id = ? AND user_id = ? LIMIT 1",
            (channel_id, user_id),
        ).fetchone() is not None

    def channel_kind(self, channel_id: str) -> str:
        with self._connection() as conn:
            row = conn.execute("SELECT kind FROM channels WHERE id = ?", (channel_id,)).fetchone()
        return str(row["kind"]) if row is not None and row["kind"] else "chat"

    def is_member(self, channel_id: str, user_id: str) -> bool:
        with self._connection() as conn:
            return self._is_member(conn, channel_id, user_id)

    def members(self, channel_id: str, user_id: str | None = None) -> list[dict[str, str]]:
        with self._connection() as conn:
            if user_id is not None and not self._is_member(conn, channel_id, user_id):
                raise ValueError("not a member of this channel")
            rows = conn.execute(
                "SELECT user_id, role FROM channel_members WHERE channel_id = ? "
                "ORDER BY added_at, user_id",
                (channel_id,),
            ).fetchall()
        return [{"user_id": str(row["user_id"]), "role": str(row["role"])} for row in rows]

    def add_member(self, channel_id: str, actor: str, user_id: str, role: str = "member") -> None:
        """An existing member invites another user into the channel."""
        if not str(user_id or "").strip():
            raise ValueError("user_id cannot be empty")
        with self._lock, self._connection() as conn:
            if not self._is_member(conn, channel_id, actor):
                raise ValueError("not a member of this channel")
            if conn.execute("SELECT 1 FROM channels WHERE id = ?", (channel_id,)).fetchone() is None:
                raise ValueError("channel does not exist")
            conn.execute(
                "INSERT OR IGNORE INTO channel_members (channel_id, user_id, role, added_at) "
                "VALUES (?, ?, ?, ?)",
                (channel_id, user_id, role, _now()),
            )

    def remove_member(self, channel_id: str, actor: str, user_id: str) -> None:
        with self._lock, self._connection() as conn:
            row = conn.execute(
                "SELECT role FROM channel_members WHERE channel_id = ? AND user_id = ?",
                (channel_id, actor),
            ).fetchone()
            if row is None:
                raise ValueError("not a member of this channel")
            owner = conn.execute(
                "SELECT user_id FROM channels WHERE id = ?", (channel_id,)
            ).fetchone()
            if actor != user_id and (owner is None or str(owner["user_id"]) != actor):
                raise ValueError("only the owner can remove another member")
            conn.execute(
                "DELETE FROM channel_members WHERE channel_id = ? AND user_id = ?",
                (channel_id, user_id),
            )

    def messages(
        self, channel_id: str, user_id: str, limit: int
    ) -> list[ChannelMessage]:
        with self._connection() as conn:
            if not self._is_member(conn, channel_id, user_id):
                return []
            rows = conn.execute(
                "SELECT id, user_id, role, content, views FROM channel_messages "
                "WHERE channel_id = ? ORDER BY id DESC LIMIT ?",
                (channel_id, max(1, int(limit))),
            ).fetchall()
        return [
            ChannelMessage(
                role=row["role"],
                content=row["content"],
                id=str(row["id"]),
                views=row["views"] or "",
                author=str(row["user_id"]),
            )
            for row in reversed(rows)
        ]

    def append(
        self, channel_id: str, user_id: str, role: str, content: str, views: str = ""
    ) -> None:
        now = _now()
        with self._lock, self._connection() as conn:
            target = conn.execute(
                "SELECT title FROM channels WHERE id = ?", (channel_id,)
            ).fetchone()
            if target is None or not self._is_member(conn, channel_id, user_id):
                raise ValueError("channel does not belong to this user")
            conn.execute(
                "INSERT INTO channel_messages (channel_id, user_id, role, content, views, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (channel_id, user_id, role, content, views or "", now),
            )
            title = target["title"] or (
                _title(content, self.title_max_chars) if role == "user" else ""
            )
            conn.execute(
                "UPDATE channels SET title = ?, last_message_at = ? WHERE id = ?",
                (title, now, channel_id),
            )

    def rename(self, channel_id: str, user_id: str, title: str) -> None:
        """Retitle a channel the user belongs to."""
        with self._lock, self._connection() as conn:
            if not self._is_member(conn, channel_id, user_id):
                raise ValueError("channel does not belong to this user")
            conn.execute(
                "UPDATE channels SET title = ? WHERE id = ?",
                (_stored_title(title, self.title_max_chars), channel_id),
            )

    def delete(self, channel_id: str, user_id: str) -> None:
        """Delete an owned channel and its messages. The messages go first: there is no cascade."""
        with self._lock, self._connection() as conn:
            owned = conn.execute(
                "SELECT 1 FROM channels WHERE id = ? AND user_id = ?", (channel_id, user_id)
            ).fetchone()
            if owned is None:
                raise ValueError("channel does not belong to this user")
            conn.execute(
                "DELETE FROM channel_messages WHERE channel_id = ?", (channel_id,)
            )
            conn.execute(
                "DELETE FROM channel_members WHERE channel_id = ?", (channel_id,)
            )
            conn.execute(
                "DELETE FROM channels WHERE id = ?", (channel_id,)
            )


class PostgresChannelStore:
    """The same contract on PostgreSQL with a warm connection and short read-through caches.

    `psycopg` is imported only when this backend is selected. One autocommit connection is kept
    under a lock (a fresh connection to a remote host pays TLS/auth per query), and the sidebar
    and message reads use small LRU/TTL caches because a page render asks for them repeatedly.
    Mutations invalidate their affected caches immediately.
    """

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
        self._lock = threading.RLock()
        self._cache_lock = threading.RLock()
        self._conn: Any = None
        self._messages_cache: OrderedDict[
            tuple[str, str, int], tuple[float, tuple[ChannelMessage, ...]]
        ] = OrderedDict()
        # user_id -> (stored_at, rows); rows carry `has_messages` so the sidebar can filter
        # empty drafts without another query.
        self._sidebar_cache: OrderedDict[
            str, tuple[float, tuple[dict[str, Any], ...]]
        ] = OrderedDict()
        # Bumped on every sidebar mutation so an in-flight SELECT cannot repopulate stale rows.
        self._sidebar_versions: dict[str, int] = {}
        self._init()

    def _close_quietly(self) -> None:
        conn, self._conn = self._conn, None
        close = getattr(conn, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    def close(self) -> None:
        """Release the long-lived connection on app shutdown."""
        with self._lock:
            self._close_quietly()

    def _connection(self) -> Any:
        conn = self._conn
        if conn is None or getattr(conn, "closed", False):
            conn = self._psycopg.connect(
                self.dsn, row_factory=self._dict_row, autocommit=True
            )
            self._conn = conn
        return conn

    def _execute(
        self, sql: str, params: tuple[Any, ...] = (), *, fetch: bool = False
    ) -> list[Any]:
        with self._lock:
            conn = self._connection()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    rows = cur.fetchall() if fetch and cur.description is not None else []
                return rows
            except Exception:
                self._close_quietly()
                raise

    def _invalidate_messages(self, user_id: str, channel_id: str) -> None:
        with self._cache_lock:
            for key in list(self._messages_cache):
                if key[0] == user_id and key[1] == channel_id:
                    self._messages_cache.pop(key, None)

    def _touch_sidebar(self, user_id: str) -> None:
        self._sidebar_versions[user_id] = self._sidebar_versions.get(user_id, 0) + 1

    def _invalidate_sidebar(self, user_id: str) -> None:
        with self._cache_lock:
            self._sidebar_cache.pop(user_id, None)
            self._touch_sidebar(user_id)

    def _invalidate_all_sidebar(self) -> None:
        with self._cache_lock:
            self._sidebar_cache.clear()
            for user in list(self._sidebar_versions):
                self._sidebar_versions[user] += 1

    def _store_sidebar_cache(
        self, user_id: str, rows: tuple[dict[str, Any], ...]
    ) -> None:
        """Insert a sidebar snapshot as most-recently-used and evict over the caps."""
        self._sidebar_cache.pop(user_id, None)
        self._sidebar_cache[user_id] = (time.monotonic(), rows)
        self._sidebar_cache.move_to_end(user_id)
        while len(self._sidebar_cache) > _MAX_CACHED_USERS:
            self._sidebar_cache.popitem(last=False)
        total_rows = sum(len(entry[1]) for entry in self._sidebar_cache.values())
        while len(self._sidebar_cache) > 1 and total_rows > _MAX_CACHED_SIDEBAR_ROWS:
            _, (_, evicted) = self._sidebar_cache.popitem(last=False)
            total_rows -= len(evicted)

    def _init(self) -> None:
        self._execute(
            """
            CREATE TABLE IF NOT EXISTS channels (
                id              text PRIMARY KEY,
                user_id         text NOT NULL,
                title           text NOT NULL DEFAULT '',
                kind            text NOT NULL DEFAULT 'chat',
                task_id         text,
                created_at      timestamptz NOT NULL DEFAULT now(),
                last_message_at timestamptz
            );
            CREATE INDEX IF NOT EXISTS idx_channels_user
                ON channels (user_id, COALESCE(last_message_at, created_at) DESC);
            CREATE TABLE IF NOT EXISTS channel_members (
                channel_id  text NOT NULL,
                user_id     text NOT NULL,
                role        text NOT NULL DEFAULT 'member',
                added_at    timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY (channel_id, user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_channel_members_user
                ON channel_members (user_id, channel_id);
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
            ALTER TABLE channels
                ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'chat';
            ALTER TABLE channels
                ADD COLUMN IF NOT EXISTS task_id text;
            ALTER TABLE channel_messages
                ADD COLUMN IF NOT EXISTS views text NOT NULL DEFAULT '';
            INSERT INTO channel_members (channel_id, user_id, role)
                SELECT id, user_id, 'owner' FROM channels
                ON CONFLICT (channel_id, user_id) DO NOTHING;
            """
        )

    def _row(self, row: dict[str, Any]) -> Channel:
        return Channel(
            id=row["id"],
            title=row["title"] or "新对话",
            kind=row.get("kind") or "chat",
            task_id=row.get("task_id"),
        )

    def _sidebar_rows(self, user_id: str) -> tuple[dict[str, Any], ...]:
        """All live channels for a user in one batch snapshot (one query, cached briefly)."""
        now = time.monotonic()
        with self._cache_lock:
            cached = self._sidebar_cache.get(user_id)
            if cached is not None and now - cached[0] < _SIDEBAR_CACHE_SECONDS:
                self._sidebar_cache.move_to_end(user_id)
                return cached[1]
            version = self._sidebar_versions.get(user_id, 0)
        rows = self._execute(
            "SELECT c.id, c.title, c.kind, c.task_id, "
            "EXISTS (SELECT 1 FROM channel_messages m WHERE m.channel_id = c.id) AS has_messages "
            "FROM channels c JOIN channel_members cm "
            "  ON cm.channel_id = c.id AND cm.user_id = %s "
            "ORDER BY COALESCE(c.last_message_at, c.created_at) DESC, c.id DESC",
            (user_id,),
            fetch=True,
        )
        normalized = tuple(
            {
                "id": row["id"],
                "title": row.get("title") or "新对话",
                "kind": row.get("kind") or "chat",
                "task_id": row.get("task_id"),
                "has_messages": bool(row.get("has_messages")),
            }
            for row in rows
        )
        with self._cache_lock:
            if self._sidebar_versions.get(user_id, 0) == version:
                self._store_sidebar_cache(user_id, normalized)
        return normalized

    def create(
        self,
        user_id: str,
        title: str = "新对话",
        *,
        channel_id: str | None = None,
        kind: str = "chat",
        task_id: str | None = None,
        members: list[str] | None = None,
    ) -> Channel:
        channel_id = channel_id or uuid.uuid4().hex
        self._execute(
            "INSERT INTO channels (id, user_id, title, kind, task_id) "
            "VALUES (%s, %s, %s, %s, %s)",
            (channel_id, user_id, _stored_title(title, self.title_max_chars), kind, task_id),
        )
        self._execute(
            "INSERT INTO channel_members (channel_id, user_id, role) "
            "VALUES (%s, %s, 'owner') ON CONFLICT (channel_id, user_id) DO NOTHING",
            (channel_id, user_id),
        )
        for member in members or []:
            if member and member != user_id:
                self._execute(
                    "INSERT INTO channel_members (channel_id, user_id, role) "
                    "VALUES (%s, %s, 'member') ON CONFLICT (channel_id, user_id) DO NOTHING",
                    (channel_id, member),
                )
        self._invalidate_all_sidebar()
        return Channel(
            id=channel_id,
            title=title[: self.title_max_chars],
            kind=kind,
            task_id=task_id,
        )

    def ensure(self, user_id: str) -> Channel:
        rows = self._sidebar_rows(user_id)
        if not rows:
            return self.create(user_id)
        ordered = sorted(
            rows,
            key=lambda row: (
                1 if row.get("kind") == "task" else 0,
                0 if row["has_messages"] else 1,
            ),
        )
        return self._row(ordered[0])

    def list(self, user_id: str) -> list[Channel]:
        return [self._row(row) for row in self._sidebar_rows(user_id)]

    def list_for_sidebar(self, user_id: str, selected: str | None) -> list[Channel]:
        """Non-empty channels, task channels, and the selected empty draft."""
        return [
            self._row(row)
            for row in self._sidebar_rows(user_id)
            if row["has_messages"] or row.get("kind") == "task" or row["id"] == selected
        ]

    def has_messages(self, channel_id: str, user_id: str) -> bool:
        for row in self._sidebar_rows(user_id):
            if row["id"] == channel_id:
                return bool(row["has_messages"])
        return False

    def messages(
        self, channel_id: str, user_id: str, limit: int
    ) -> list[ChannelMessage]:
        limit = max(1, int(limit))
        key = (user_id, channel_id, limit)
        with self._cache_lock:
            cached = self._messages_cache.get(key)
            if cached is not None and time.monotonic() - cached[0] < _MESSAGE_CACHE_SECONDS:
                self._messages_cache.move_to_end(key)
                return list(cached[1])
        with self._lock:
            with self._cache_lock:
                cached = self._messages_cache.get(key)
                if cached is not None and time.monotonic() - cached[0] < _MESSAGE_CACHE_SECONDS:
                    self._messages_cache.move_to_end(key)
                    return list(cached[1])
            rows = self._execute(
                "SELECT m.id, m.user_id, m.role, m.content, m.views FROM channel_messages m "
                "JOIN channel_members cm ON cm.channel_id = m.channel_id AND cm.user_id = %s "
                "WHERE m.channel_id = %s ORDER BY m.id DESC LIMIT %s",
                (user_id, channel_id, limit),
                fetch=True,
            )
            result = tuple(
                ChannelMessage(
                    role=row["role"],
                    content=row["content"],
                    id=str(row["id"]),
                    views=row.get("views") or "",
                    author=str(row.get("user_id") or ""),
                )
                for row in reversed(rows)
            )
            with self._cache_lock:
                self._messages_cache.pop(key, None)
                self._messages_cache[key] = (time.monotonic(), result)
                self._messages_cache.move_to_end(key)
                while len(self._messages_cache) > _MAX_CACHED_MESSAGES:
                    self._messages_cache.popitem(last=False)
            return list(result)

    def append(
        self, channel_id: str, user_id: str, role: str, content: str, views: str = ""
    ) -> None:
        fallback_title = _title(content, self.title_max_chars) if role == "user" else ""
        # One data-modifying CTE does the insert and the channel's title/activity bump.
        sql = (
            "WITH target AS ("
            "  SELECT c.id FROM channels c JOIN channel_members cm "
            "    ON cm.channel_id = c.id AND cm.user_id = %s WHERE c.id = %s"
            "), inserted AS ("
            "  INSERT INTO channel_messages (channel_id, user_id, role, content, views) "
            "  SELECT id, %s, %s, %s, %s FROM target RETURNING channel_id"
            ") "
            "UPDATE channels s SET title = COALESCE(NULLIF(s.title, ''), %s), "
            "  last_message_at = now() "
            "WHERE s.id = %s AND EXISTS (SELECT 1 FROM inserted) RETURNING s.id"
        )
        rows = self._execute(
            sql,
            (user_id, channel_id, user_id, role, content, views or "", fallback_title, channel_id),
            fetch=True,
        )
        if not rows:
            raise ValueError("channel does not belong to this user")
        with self._cache_lock:
            for key in list(self._messages_cache):
                if key[1] == channel_id:
                    self._messages_cache.pop(key, None)
        self._invalidate_all_sidebar()

    def rename(self, channel_id: str, user_id: str, title: str) -> None:
        """Retitle a channel the user belongs to and invalidate cached sidebars."""
        rows = self._execute(
            "UPDATE channels c SET title = %s WHERE c.id = %s AND EXISTS ("
            "  SELECT 1 FROM channel_members cm WHERE cm.channel_id = c.id AND cm.user_id = %s"
            ") RETURNING c.id",
            (_stored_title(title, self.title_max_chars), channel_id, user_id),
            fetch=True,
        )
        if not rows:
            raise ValueError("channel does not belong to this user")
        self._invalidate_all_sidebar()

    def delete(self, channel_id: str, user_id: str) -> None:
        """Delete an owned channel and its messages and members."""
        with self._lock:
            owned = self._execute(
                "SELECT 1 FROM channels WHERE id = %s AND user_id = %s",
                (channel_id, user_id),
                fetch=True,
            )
            if not owned:
                raise ValueError("channel does not belong to this user")
            self._execute("DELETE FROM channel_messages WHERE channel_id = %s", (channel_id,))
            self._execute("DELETE FROM channel_members WHERE channel_id = %s", (channel_id,))
            self._execute(
                "DELETE FROM channels WHERE id = %s AND user_id = %s", (channel_id, user_id)
            )
            with self._cache_lock:
                for key in list(self._messages_cache):
                    if key[1] == channel_id:
                        self._messages_cache.pop(key, None)
            self._invalidate_all_sidebar()

    def channel_kind(self, channel_id: str) -> str:
        rows = self._execute("SELECT kind FROM channels WHERE id = %s", (channel_id,), fetch=True)
        return str(rows[0].get("kind") or "chat") if rows else "chat"

    def is_member(self, channel_id: str, user_id: str) -> bool:
        rows = self._execute(
            "SELECT 1 FROM channel_members WHERE channel_id = %s AND user_id = %s",
            (channel_id, user_id),
            fetch=True,
        )
        return bool(rows)

    def members(self, channel_id: str, user_id: str | None = None) -> list[dict[str, str]]:
        if user_id is not None and not self.is_member(channel_id, user_id):
            raise ValueError("not a member of this channel")
        rows = self._execute(
            "SELECT user_id, role FROM channel_members WHERE channel_id = %s "
            "ORDER BY added_at, user_id",
            (channel_id,),
            fetch=True,
        )
        return [{"user_id": str(row["user_id"]), "role": str(row["role"])} for row in rows]

    def add_member(self, channel_id: str, actor: str, user_id: str, role: str = "member") -> None:
        if not str(user_id or "").strip():
            raise ValueError("user_id cannot be empty")
        if not self.is_member(channel_id, actor):
            raise ValueError("not a member of this channel")
        if not self._execute("SELECT 1 FROM channels WHERE id = %s", (channel_id,), fetch=True):
            raise ValueError("channel does not exist")
        self._execute(
            "INSERT INTO channel_members (channel_id, user_id, role) "
            "VALUES (%s, %s, %s) ON CONFLICT (channel_id, user_id) DO NOTHING",
            (channel_id, user_id, role),
        )
        self._invalidate_all_sidebar()

    def remove_member(self, channel_id: str, actor: str, user_id: str) -> None:
        actor_role = self._execute(
            "SELECT cm.role, c.user_id AS owner FROM channel_members cm "
            "JOIN channels c ON c.id = cm.channel_id "
            "WHERE cm.channel_id = %s AND cm.user_id = %s",
            (channel_id, actor),
            fetch=True,
        )
        if not actor_role:
            raise ValueError("not a member of this channel")
        owner = str(actor_role[0].get("owner") or "")
        if actor != user_id and owner != actor:
            raise ValueError("only the owner can remove another member")
        self._execute(
            "DELETE FROM channel_members WHERE channel_id = %s AND user_id = %s",
            (channel_id, user_id),
        )
        self._invalidate_all_sidebar()


def build_store(backend: str, *, path: str, dsn: str, title_max_chars: int) -> Any:
    """Build the configured backend; PostgreSQL is selected explicitly, never by import luck."""
    if backend == "sqlite":
        return SQLiteChannelStore(path, title_max_chars)
    if backend == "postgres":
        if not dsn:
            raise ValueError("channel.backend = 'postgres' needs channel.dsn")
        return PostgresChannelStore(dsn, title_max_chars)
    raise ValueError(f"unknown channel backend: {backend!r} (expected sqlite or postgres)")
