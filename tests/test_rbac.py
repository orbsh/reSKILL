"""The role graph and the policy behind `skill.filter`."""

from __future__ import annotations

import unittest

from reskill.skills.rbac import Group, MemoryRoleSource, RbacPolicy, RoleGraph


class TestRoleGraph(unittest.TestCase):
    def test_subtree_is_the_group_and_its_children(self) -> None:
        graph = RoleGraph(
            [
                Group(id="root"),
                Group(id="dept", parent="root"),
                Group(id="team", parent="dept"),
            ]
        )
        self.assertEqual(graph.subtree("dept"), ("dept", "team"))
        self.assertEqual(graph.subtree("root"), ("root", "dept", "team"))

    def test_forest_of_several_roots(self) -> None:
        graph = RoleGraph([Group(id="a"), Group(id="b")])
        self.assertEqual(len(graph), 2)
        self.assertEqual(graph.subtree("b"), ("b",))

    def test_unknown_group_has_no_subtree(self) -> None:
        self.assertEqual(RoleGraph([Group(id="a")]).subtree("gone"), ())

    def test_cycle_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            RoleGraph([Group(id="a", parent="b"), Group(id="b", parent="a")])

    def test_missing_parent_becomes_a_root_with_a_warning(self) -> None:
        graph = RoleGraph([Group(id="a", parent="gone")])
        self.assertEqual(graph.subtree("a"), ("a",))
        self.assertTrue(graph.warnings)


class TestPolicy(unittest.TestCase):
    def setUp(self) -> None:
        source = MemoryRoleSource()
        source.create_role("admin")
        source.set_role_skills("admin", {"a", "b"})
        source.assign_user_role("alice", "admin")
        source.create_role("viewer")
        source.set_role_skills("viewer", {"b", "c"})
        source.assign_user_role("bob", "viewer")
        self.source = source
        self.policy = RbacPolicy()
        self.policy.attach(source)

    def test_direct_role(self) -> None:
        self.assertEqual(self.policy.permissions("alice"), frozenset({"a", "b"}))

    def test_several_roles_union(self) -> None:
        self.source.assign_user_role("alice", "viewer")
        self.assertEqual(self.policy.permissions("alice"), frozenset({"a", "b", "c"}))

    def test_a_grant_is_the_only_permission(self) -> None:
        # viewer grants {b, c}: holding it adds c and takes nothing from admin's {a, b}
        self.source.assign_user_role("alice", "viewer")
        self.assertEqual(self.policy.permissions("alice"), frozenset({"a", "b", "c"}))
        self.source.set_role_skills("viewer", {"c"})
        self.assertEqual(self.policy.permissions("alice"), frozenset({"a", "b", "c"}))

    def test_group_inheritance_runs_upward(self) -> None:
        self.source.add_group(Group(id="dept"))
        self.source.add_group(Group(id="team", parent="dept"))
        self.source.create_role("leaf")
        self.source.set_role_skills("leaf", {"leaf-only"})
        self.source.assign_group_role("team", "leaf")
        self.source.create_role("head")
        self.source.set_role_skills("head", {"head-only"})
        self.source.assign_group_role("dept", "head")
        self.source.add_member("team", "carol")
        self.source.add_member("dept", "dave")
        # The department contains its teams; a team does not inherit from its department.
        self.assertEqual(self.policy.permissions("carol"), frozenset({"leaf-only"}))
        self.assertEqual(self.policy.permissions("dave"), frozenset({"leaf-only", "head-only"}))

    def test_aggregation_does_not_cross_trees(self) -> None:
        # A forest: each root is its own tree, and roles never travel between trees.
        self.source.add_group(Group(id="sales"))
        self.source.add_group(Group(id="eng"))
        self.source.add_group(Group(id="eng/core", parent="eng"))
        self.source.create_role("core")
        self.source.set_role_skills("core", {"core-only"})
        self.source.assign_group_role("eng/core", "core")
        self.source.add_member("sales", "sam")
        self.source.add_member("eng", "erin")
        self.assertEqual(self.policy.permissions("sam"), frozenset())
        self.assertEqual(self.policy.permissions("erin"), frozenset({"core-only"}))

    def test_anonymous_is_empty(self) -> None:
        self.assertEqual(self.policy.permissions(None), frozenset())
        self.assertEqual(self.policy.permissions(""), frozenset())

    def test_no_source_denies(self) -> None:
        policy = RbacPolicy()
        self.assertEqual(policy.permissions("alice"), frozenset())

    def test_failing_source_denies_and_recovers(self) -> None:
        class Broken(MemoryRoleSource):
            name = "broken"

            def __init__(self) -> None:
                super().__init__()
                self.fail = True

            def version(self) -> str:
                if self.fail:
                    raise RuntimeError("db down")
                return super().version()

        broken = Broken()
        broken.create_role("admin")
        broken.set_role_skills("admin", {"a"})
        broken.assign_user_role("alice", "admin")
        policy = RbacPolicy(ttl=0.0)
        policy.attach(broken)
        self.assertEqual(policy.permissions("alice"), frozenset())
        self.assertIn("db down", policy.status()["error"])
        broken.fail = False
        self.assertEqual(policy.permissions("alice"), frozenset({"a"}))

    def test_version_change_refreshes_without_reattach(self) -> None:
        self.assertEqual(self.policy.permissions("alice"), frozenset({"a", "b"}))
        self.source.set_role_skills("admin", {"a", "b", "d"})
        self.assertEqual(self.policy.permissions("alice"), frozenset({"a", "b", "d"}))

    def test_unknown_role_in_a_group_is_reported_not_fatal(self) -> None:
        self.source.add_group(Group(id="dept"))
        self.source.assign_group_role("dept", "ghost")
        self.source.add_member("dept", "erin")
        self.assertEqual(self.policy.permissions("erin"), frozenset())
        snapshot = self.policy.refresh(force=True)
        assert snapshot is not None
        self.assertTrue(any("ghost" in warning for warning in snapshot.warnings))

    def test_status_exposes_the_source(self) -> None:
        self.policy.permissions("alice")
        status = self.policy.status()
        self.assertEqual(status["source"], "memory")
        self.assertIsNotNone(status["version"])
        self.assertGreaterEqual(status["roles"], 2)


if __name__ == "__main__":
    unittest.main()
