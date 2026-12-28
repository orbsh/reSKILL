"""SQLite-backed UserSkillStore, peer to the file backend."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .contract import SkillBundle, SkillChange, SkillSummary
from .file_store import safe_name, safe_owner

__all__ = ["SQLiteUserSkillStore"]


def _safe_rel(path: str) -> str:
    value = str(path or "").replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    if not value or value.startswith("/"):
        raise ValueError("invalid skill file path")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid skill file path")
    return "/".join(parts)


class SQLiteUserSkillStore:
    """Database peer: one owner/name row plus its files; the contract stays identical."""

    def __init__(self, path: str) -> None:
        target = Path(path)
        if target.parent and str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._listeners: list[Callable[[SkillChange], None]] = []
        self._conn = sqlite3.connect(str(target), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS user_skill_revision ("
                " owner_id TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 0)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS user_skill ("
                " owner_id TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',"
                " format TEXT NOT NULL DEFAULT 'classic', updated_at REAL NOT NULL,"
                " PRIMARY KEY (owner_id, name))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS user_skill_file ("
                " owner_id TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL,"
                " content BLOB, PRIMARY KEY (owner_id, name, path))"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def revision(self, owner_id: str) -> int:
        owner_id = safe_owner(owner_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT revision FROM user_skill_revision WHERE owner_id = ?", (owner_id,)
            ).fetchone()
        return int(row["revision"]) if row is not None else 0

    def list(self, owner_id: str) -> list[SkillSummary]:
        owner_id = safe_owner(owner_id)
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, description, format, updated_at FROM user_skill"
                " WHERE owner_id = ? ORDER BY name ASC",
                (owner_id,),
            ).fetchall()
            revision = self.revision(owner_id)
        return [
            SkillSummary(
                name=str(row["name"]),
                description=str(row["description"]),
                revision=revision,
                updated_at=float(row["updated_at"]),
                format=str(row["format"]),
            )
            for row in rows
        ]

    def get(self, owner_id: str, name: str) -> SkillBundle | None:
        owner_id = safe_owner(owner_id)
        name = safe_name(name)
        with self._lock:
            row = self._conn.execute(
                "SELECT description FROM user_skill WHERE owner_id = ? AND name = ?",
                (owner_id, name),
            ).fetchone()
            if row is None:
                return None
            files = self._conn.execute(
                "SELECT path, content FROM user_skill_file WHERE owner_id = ? AND name = ?"
                " ORDER BY path ASC",
                (owner_id, name),
            ).fetchall()
        bundle_files: dict[str, bytes | str] = {}
        for item in files:
            content = item["content"]
            bundle_files[str(item["path"])] = content
        return SkillBundle(name=name, description=str(row["description"]), files=bundle_files)

    def put(self, owner_id: str, name: str, bundle: SkillBundle) -> SkillSummary:
        owner_id = safe_owner(owner_id)
        name = safe_name(name)
        if bundle.name != name:
            raise ValueError("bundle name does not match")
        if "SKILL.md" not in bundle.files:
            raise ValueError("SKILL.md is required")
        files = {_safe_rel(path): content for path, content in bundle.files.items()}
        now = time.time()
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                existed = self._conn.execute(
                    "SELECT 1 FROM user_skill WHERE owner_id = ? AND name = ?", (owner_id, name)
                ).fetchone() is not None
                row = self._conn.execute(
                    "SELECT revision FROM user_skill_revision WHERE owner_id = ?", (owner_id,)
                ).fetchone()
                revision = (int(row["revision"]) if row is not None else 0) + 1
                self._conn.execute(
                    "INSERT INTO user_skill_revision (owner_id, revision) VALUES (?, ?)"
                    " ON CONFLICT(owner_id) DO UPDATE SET revision = excluded.revision",
                    (owner_id, revision),
                )
                self._conn.execute(
                    "INSERT INTO user_skill (owner_id, name, description, format, updated_at)"
                    " VALUES (?, ?, ?, 'classic', ?)"
                    " ON CONFLICT(owner_id, name) DO UPDATE SET"
                    " description = excluded.description, updated_at = excluded.updated_at",
                    (owner_id, name, bundle.description, now),
                )
                self._conn.execute(
                    "DELETE FROM user_skill_file WHERE owner_id = ? AND name = ?", (owner_id, name)
                )
                for rel, content in files.items():
                    value = content if isinstance(content, bytes) else str(content)
                    self._conn.execute(
                        "INSERT INTO user_skill_file (owner_id, name, path, content)"
                        " VALUES (?, ?, ?, ?)",
                        (owner_id, name, rel, value),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            change = SkillChange(
                owner_id=owner_id,
                name=name,
                kind="updated" if existed else "created",
                revision=revision,
            )
        self._emit(change)
        return SkillSummary(
            name=name,
            description=bundle.description,
            revision=revision,
            updated_at=now,
        )

    def delete(self, owner_id: str, name: str) -> bool:
        owner_id = safe_owner(owner_id)
        name = safe_name(name)
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                existed = self._conn.execute(
                    "SELECT 1 FROM user_skill WHERE owner_id = ? AND name = ?", (owner_id, name)
                ).fetchone() is not None
                if not existed:
                    self._conn.commit()
                    return False
                self._conn.execute(
                    "DELETE FROM user_skill_file WHERE owner_id = ? AND name = ?", (owner_id, name)
                )
                self._conn.execute(
                    "DELETE FROM user_skill WHERE owner_id = ? AND name = ?", (owner_id, name)
                )
                row = self._conn.execute(
                    "SELECT revision FROM user_skill_revision WHERE owner_id = ?", (owner_id,)
                ).fetchone()
                revision = (int(row["revision"]) if row is not None else 0) + 1
                self._conn.execute(
                    "INSERT INTO user_skill_revision (owner_id, revision) VALUES (?, ?)"
                    " ON CONFLICT(owner_id) DO UPDATE SET revision = excluded.revision",
                    (owner_id, revision),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            change = SkillChange(owner_id=owner_id, name=name, kind="deleted", revision=revision)
        self._emit(change)
        return True

    def subscribe(self, listener: Callable[[SkillChange], None]) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    def _emit(self, change: SkillChange) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(change)
            except Exception:
                pass
