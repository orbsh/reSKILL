"""SQLite role source for `skill_rbac`.

The whole role graph is read into one snapshot; per-user membership is read on demand and cached by
the policy. Every write bumps `meta.version`, which is the policy's only invalidation signal.

The schema is deliberately a plain adjacency list. There is no recursive CTE anywhere: the graph is
small (departments, not events), so it is read whole and walked in Python, where the cycle check and
the ancestor loop already live.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable
from pathlib import Path

from reskill.skills.rbac import Group, Role, RoleSnapshot, UserAssignment, build_snapshot

__all__ = ["RbacSqliteStore", "SCHEMA"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta   (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS role   (id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS grant_ (role_id TEXT NOT NULL, skill TEXT NOT NULL, PRIMARY KEY (role_id, skill));
CREATE TABLE IF NOT EXISTS grp    (id TEXT PRIMARY KEY, parent TEXT, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS member (group_id TEXT NOT NULL, user_id TEXT NOT NULL, PRIMARY KEY (group_id, user_id));
CREATE TABLE IF NOT EXISTS held   (user_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY (user_id, role_id));
CREATE TABLE IF NOT EXISTS gheld  (group_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY (group_id, role_id));
"""


class RbacSqliteStore:
    """`RoleSource` over SQLite; one connection per operation, no shared cursor."""

    name = "rbac_sql:sqlite"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    # -- plumbing ---------------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(role)")}
            if "description" not in columns:
                conn.execute("ALTER TABLE role ADD COLUMN description TEXT NOT NULL DEFAULT ''")
            row = conn.execute("SELECT v FROM meta WHERE k = 'version'").fetchone()
            if row is None:
                conn.execute("INSERT INTO meta (k, v) VALUES ('version', '1')")
            conn.commit()

    def _bump(self, conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE meta SET v = CAST(v AS INTEGER) + 1 WHERE k = 'version'")

    # -- reads ------------------------------------------------------------------------------

    def version(self) -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT v FROM meta WHERE k = 'version'").fetchone()
            return str(row["v"]) if row else "0"

    def snapshot(self) -> RoleSnapshot:
        with self._connect() as conn:
            version = self.version()
            roles: dict[str, Role] = {}
            for row in conn.execute("SELECT id, name, description FROM role ORDER BY id"):
                roles[row["id"]] = Role(id=row["id"], name=row["name"], description=row["description"] or "")
            allow: dict[str, set[str]] = {role_id: set() for role_id in roles}
            for row in conn.execute("SELECT role_id, skill FROM grant_"):
                allow.setdefault(row["role_id"], set()).add(row["skill"])
            merged = [
                Role(
                    id=role_id,
                    name=roles[role_id].name if role_id in roles else "",
                    allow=frozenset(allow.get(role_id, ())),
                    description=roles[role_id].description if role_id in roles else "",
                )
                for role_id in sorted(set(allow) | set(roles))
            ]
            groups = [
                Group(id=row["id"], parent=row["parent"], name=row["name"])
                for row in conn.execute("SELECT id, parent, name FROM grp ORDER BY id")
            ]
            group_roles: dict[str, set[str]] = {}
            for row in conn.execute("SELECT group_id, role_id FROM gheld"):
                group_roles.setdefault(row["group_id"], set()).add(row["role_id"])
            return build_snapshot(version, merged, groups, group_roles)

    def user_roles(self, user_id: str) -> UserAssignment:
        with self._connect() as conn:
            roles = {
                row["role_id"]
                for row in conn.execute("SELECT role_id FROM held WHERE user_id = ?", (user_id,))
            }
            groups = {
                row["group_id"]
                for row in conn.execute("SELECT group_id FROM member WHERE user_id = ?", (user_id,))
            }
            return UserAssignment(roles=frozenset(roles), groups=frozenset(groups))

    # -- writes -----------------------------------------------------------------------------

    def create_role(self, name: str, description: str = "", *, role_id: str | None = None) -> str:
        role_id = role_id or name
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO role (id, name, description) VALUES (?, ?, ?)",
                (role_id, name, description),
            )
            self._bump(conn)
            conn.commit()
        return role_id

    def update_role(
        self,
        role_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT name, description FROM role WHERE id = ?", (role_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown role: {role_id!r}")
            next_name = row["name"] if name is None else name
            next_description = row["description"] if description is None else description
            conn.execute(
                "UPDATE role SET name = ?, description = ? WHERE id = ?",
                (next_name, next_description, role_id),
            )
            self._bump(conn)
            conn.commit()

    def delete_role(self, role_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM grant_ WHERE role_id = ?", (role_id,))
            conn.execute("DELETE FROM held WHERE role_id = ?", (role_id,))
            conn.execute("DELETE FROM gheld WHERE role_id = ?", (role_id,))
            conn.execute("DELETE FROM role WHERE id = ?", (role_id,))
            self._bump(conn)
            conn.commit()

    def set_role_skills(self, role_id: str, skills: Collection[str]) -> None:
        with self._connect() as conn:
            if conn.execute("SELECT 1 FROM role WHERE id = ?", (role_id,)).fetchone() is None:
                raise KeyError(f"unknown role: {role_id!r}")
            conn.execute("DELETE FROM grant_ WHERE role_id = ?", (role_id,))
            conn.executemany(
                "INSERT OR IGNORE INTO grant_ (role_id, skill) VALUES (?, ?)",
                [(role_id, str(skill)) for skill in skills],
            )
            self._bump(conn)
            conn.commit()

    def assign_user_role(self, user_id: str, role_id: str) -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO held (user_id, role_id) VALUES (?, ?)", (user_id, role_id))
            self._bump(conn)
            conn.commit()

    def revoke_user_role(self, user_id: str, role_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM held WHERE user_id = ? AND role_id = ?", (user_id, role_id))
            self._bump(conn)
            conn.commit()

    # -- graph edits (page, tests) ----------------------------------------------------------

    def add_group(self, group: Group) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO grp (id, parent, name) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET parent = excluded.parent, name = excluded.name",
                (group.id, group.parent, group.name),
            )
            self._bump(conn)
            conn.commit()

    def assign_group_role(self, group_id: str, role_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO gheld (group_id, role_id) VALUES (?, ?)", (group_id, role_id)
            )
            self._bump(conn)
            conn.commit()

    def revoke_group_role(self, group_id: str, role_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM gheld WHERE group_id = ? AND role_id = ?", (group_id, role_id))
            self._bump(conn)
            conn.commit()

    def add_member(self, group_id: str, user_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO member (group_id, user_id) VALUES (?, ?)", (group_id, user_id)
            )
            self._bump(conn)
            conn.commit()

    def groups(self) -> Iterable[Group]:
        with self._connect() as conn:
            return [
                Group(id=row["id"], parent=row["parent"], name=row["name"])
                for row in conn.execute("SELECT id, parent, name FROM grp ORDER BY id")
            ]
