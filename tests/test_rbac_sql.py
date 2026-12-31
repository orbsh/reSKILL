"""The SQLite role source: schema, reads, writes, versioning, bad data."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reskill.extensions.rbac_sql.store import RbacSqliteStore
from reskill.skills.rbac import Group, RbacPolicy


class TestSqliteSource(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = RbacSqliteStore(Path(self._tmp.name) / "rbac.sqlite3")
        self.store.ensure_schema()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_schema_is_idempotent(self) -> None:
        version = self.store.version()
        self.store.ensure_schema()
        self.assertEqual(self.store.version(), version)

    def test_roundtrip_and_versions(self) -> None:
        start = int(self.store.version())
        role = self.store.create_role("admin")
        self.store.set_role_skills(role, {"a", "b"})
        self.store.assign_user_role("alice", role)
        self.assertGreater(int(self.store.version()), start)

        snapshot = self.store.snapshot()
        self.assertEqual(set(snapshot.roles), {"admin"})
        assignment = self.store.user_roles("alice")
        self.assertEqual(assignment.roles, {"admin"})

        policy = RbacPolicy()
        policy.attach(self.store)
        self.assertEqual(policy.permissions("alice"), frozenset({"a", "b"}))

    def test_group_inheritance(self) -> None:
        role = self.store.create_role("r")
        self.store.set_role_skills(role, {"a", "b"})
        self.store.add_group(Group(id="dept", name="Dept"))
        self.store.add_group(Group(id="team", parent="dept", name="Team"))
        self.store.assign_group_role("team", role)
        self.store.add_member("dept", "boss")
        policy = RbacPolicy()
        policy.attach(self.store)
        self.assertEqual(policy.permissions("boss"), frozenset({"a", "b"}))

    def test_role_description_update_delete_and_group_role_revoke(self) -> None:
        role = self.store.create_role("dev", "开发角色")
        self.assertEqual(self.store.snapshot().roles["dev"].description, "开发角色")
        self.store.update_role(role, name="研发", description="改过的描述")
        snap = self.store.snapshot()
        self.assertEqual(snap.roles[role].name, "研发")
        self.assertEqual(snap.roles[role].description, "改过的描述")
        self.store.add_group(Group(id="g", name="组"))
        self.store.assign_group_role("g", role)
        self.assertEqual(self.store.snapshot().group_roles["g"], frozenset({role}))
        self.store.revoke_group_role("g", role)
        self.assertNotIn(role, self.store.snapshot().group_roles.get("g", frozenset()))
        self.store.assign_user_role("alice", role)
        self.store.set_role_skills(role, {"a"})
        self.store.delete_role(role)
        snap = self.store.snapshot()
        self.assertNotIn(role, snap.roles)
        self.assertNotIn(role, self.store.user_roles("alice").roles)

    def test_old_role_table_gains_the_description_column(self) -> None:
        import sqlite3

        path = Path(self._tmp.name) / "old.sqlite3"
        with sqlite3.connect(path) as conn:
            conn.executescript(
                "CREATE TABLE role (id TEXT PRIMARY KEY, name TEXT NOT NULL);"
                "INSERT INTO role (id, name) VALUES ('old', 'Old');"
            )
        old = RbacSqliteStore(path)
        old.ensure_schema()
        self.assertEqual(old.snapshot().roles["old"].description, "")

    def test_unknown_role_write_is_refused(self) -> None:
        with self.assertRaises(KeyError):
            self.store.set_role_skills("ghost", {"a"})

    def test_cycle_in_the_group_table_is_refused_at_load(self) -> None:
        self.store.add_group(Group(id="a", parent="b"))
        self.store.add_group(Group(id="b", parent="a"))
        with self.assertRaises(ValueError):
            self.store.snapshot()

    def test_missing_parent_is_a_warning(self) -> None:
        self.store.add_group(Group(id="a", parent="gone"))
        snapshot = self.store.snapshot()
        self.assertTrue(any("gone" in warning for warning in snapshot.warnings))

    def test_a_broken_database_denies(self) -> None:
        broken = RbacSqliteStore(Path(self._tmp.name) / "missing" / "nested" / "x.sqlite3")
        policy = RbacPolicy(ttl=0.0)
        policy.attach(broken)
        self.assertEqual(policy.permissions("alice"), frozenset())


if __name__ == "__main__":
    unittest.main()
