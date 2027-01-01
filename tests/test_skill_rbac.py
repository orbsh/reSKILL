"""The RBAC extension end to end: hook wiring, fail-closed behaviour, admin page, projection.

Everything registers on a live app (`tests/harness.py`), the way `build_app` does it, so these cases
measure what the extension's own `register(api)` produces — no contribution list in between.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from reskill.core.context import AgentContext
from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.extensions.skill_rbac import state as rbac_state
from reskill.extensions.skill_rbac.page import (
    NOTE_SLOT,
    PAGE,
    STATE_SLOT,
    create_role,
    delete_role,
    update_role,
)
from reskill.extensions.skills_tree.provider import SkillsTreeProvider
from reskill.skills.access import visible_names
from reskill.skills.rbac import Group, MemoryRoleSource
from tests.fakes import FakeDevice, all_texts, run_sync
from tests.harness import fresh_app, register


def _write_skill(path: Path, description: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(
        f"---\ndescription: {description}\n---\n# {path.name}\n",
        encoding="utf-8",
    )


def _register_extension(*, admin_users: list[str] | None = None):
    app = fresh_app()
    register(app, "skill_rbac", config={"admin_users": admin_users or []})
    return app


def _source(skills: set[str], user: str = "alice", role: str = "member") -> MemoryRoleSource:
    source = MemoryRoleSource()
    source.create_role(role)
    source.set_role_skills(role, skills)
    source.assign_user_role(user, role)
    return source


def _ctx(user: str | None = "alice") -> SimpleNamespace:
    return SimpleNamespace(user_id=user)


class TestFilterWiring(unittest.TestCase):
    def setUp(self) -> None:
        self.app = fresh_app()  # the table the filters below are registered on
        rbac_state.reset_state()

    def tearDown(self) -> None:
        rbac_state.reset_state()

    def test_no_filter_handler_shows_everything(self) -> None:
        specs = [SkillSpec(name="a"), SkillSpec(name="b")]
        self.assertEqual(asyncio.run(visible_names(None, specs, hooks=self.app.hooks)), {"a", "b"})

    def test_filters_intersect_and_none_abstains(self) -> None:
        async def only_a(ctx, skills):
            return {"a"}

        async def no_opinion(ctx, skills):
            return None

        self.app.hooks.add("skill.filter", only_a, ext="one")
        self.app.hooks.add("skill.filter", no_opinion, ext="two")
        specs = [SkillSpec(name="a"), SkillSpec(name="b")]
        self.assertEqual(asyncio.run(visible_names(None, specs, hooks=self.app.hooks)), {"a"})

    def test_missing_source_denies_everything(self) -> None:
        app = _register_extension()
        specs = [SkillSpec(name="a"), SkillSpec(name="b")]
        self.assertEqual(asyncio.run(visible_names(_ctx(), specs, hooks=app.hooks)), set())

    def test_source_resolved_lazily_after_the_extension_loaded(self) -> None:
        app = _register_extension()
        source = _source({"a"})

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        specs = [SkillSpec(name="a"), SkillSpec(name="b")]
        self.assertEqual(asyncio.run(visible_names(_ctx(), specs, hooks=app.hooks)), {"a"})

    def test_anonymous_denies(self) -> None:
        app = _register_extension()
        source = _source({"a"})

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        specs = [SkillSpec(name="a")]
        self.assertEqual(asyncio.run(visible_names(_ctx(None), specs, hooks=app.hooks)), set())

    def test_group_role_reaches_the_filter(self) -> None:
        app = _register_extension()
        source = MemoryRoleSource()
        source.create_role("dept")
        source.set_role_skills("dept", {"a"})
        source.add_group(Group(id="root"))
        source.add_group(Group(id="leaf", parent="root"))
        source.assign_group_role("leaf", "dept")
        source.add_member("root", "alice")

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        specs = [SkillSpec(name="a"), SkillSpec(name="b")]
        self.assertEqual(asyncio.run(visible_names(_ctx(), specs, hooks=app.hooks)), {"a"})


class TestTreeProjection(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name) / "skills"
        _write_skill(root / "frontend", "Frontend")
        _write_skill(root / "frontend" / "react", "React hooks")
        _write_skill(root / "backend", "Backend")
        self.provider = SkillsTreeProvider(
            [str(root)],
            index_path=str(Path(self._tmp.name) / "index.sqlite3"),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_prompt_search_tools_and_load_share_the_projection(self) -> None:
        allowed = {"frontend/react"}
        prompt = self.provider.system_prompt_snippet(allowed)
        self.assertIn("react", prompt)
        self.assertNotIn("backend", prompt)
        self.assertNotIn("Backend", prompt)

        rows = self.provider.search("React hooks", allowed=allowed)
        self.assertEqual([row["skill_name"] for row in rows], ["frontend/react"])

        tools = {tool.name: tool for tool in self.provider.tool_specs(None, allowed)}
        payload = json.loads(tools["discover_skills"].handler({"query": "backend"}))
        self.assertEqual(payload["candidates"], [])
        hidden = json.loads(tools["get_skill_instructions"].handler({"skill_name": "backend"}))
        self.assertIn("not found", hidden["error"])

        with self.assertRaises(SkillNotFound):
            self.provider.load("backend", "instructions", allowed=allowed)


class TestAdminPage(unittest.TestCase):
    def setUp(self) -> None:
        rbac_state.reset_state()

    def tearDown(self) -> None:
        rbac_state.reset_state()

    def _draw(
        self,
        user: str,
        *,
        admin: bool = True,
        tab: str | None = "roles",
        creating: bool = False,
    ):
        app = _register_extension(admin_users=["alice"] if admin else [])
        device = FakeDevice(path=PAGE, app=app)
        device.data["user"] = user
        if tab is not None:
            device.data["rbac_tab"] = tab
        if creating:
            device.data["rbac_creating_role"] = True
        run_sync(app._draw(device))
        page = None
        for frame in device.frames:
            for op in frame:
                if op.get("action") == "set" and op.get("slot") == "routes":
                    page = op["data"]
        assert page is not None
        return app, device, page

    def test_admin_sees_the_two_tabs_and_the_role_create_plus(self) -> None:
        _, _, page = self._draw("alice")
        texts = all_texts(page)
        self.assertNotIn("技能权限（RBAC）", texts)
        self.assertNotIn("重载", texts)
        self.assertNotIn("只读", texts)
        self.assertIn("角色", texts)
        self.assertIn("用户", texts)
        self.assertNotIn("创建", texts)
        self.assertIsNotNone(self._node(page, "rbac-role-create-plus"))
        self.assertIsNone(self._node(page, "rbac-role-create-popover"))
        self.assertIsNone(self._node(page, "rbac-role-create-form"))

    def test_creating_a_role_is_an_inline_capsule_without_the_plus(self) -> None:
        _, _, page = self._draw("alice", creating=True)
        texts = all_texts(page)
        self.assertIn("创建", texts)
        self.assertIsNone(self._node(page, "rbac-role-create-plus"))
        self.assertIsNone(self._node(page, "rbac-role-create-popover"))
        form = self._node(page, "rbac-role-create-form")
        self.assertIsNotNone(form)
        self.assertEqual(form["type"], "loom")
        self.assertFalse(form["attrs"].get("stack"))
        self.assertIn("rx-rbac-role-creator", form["attrs"]["class"])
        self.assertEqual(
            [child["attrs"]["class"] for child in form["children"] if child["type"] == "frame"],
            [["rx-rbac-field"], ["rx-rbac-field"]],
        )
        self.assertIsNotNone(self._node(page, "rbac-role-create-cancel"))
        name_field = self._node(page, "rbac-role-create-name")
        desc_field = self._node(page, "rbac-role-create-description")
        self.assertEqual(name_field["attrs"]["head_pos"], {"h": "left", "v": "top"})
        self.assertEqual(desc_field["attrs"]["head_pos"], {"h": "left", "v": "top"})
        self.assertEqual(name_field["head"]["slot"]["value"]["default"], "角色名")
        self.assertEqual(desc_field["head"]["slot"]["value"]["default"], "描述")
        self.assertEqual(
            name_field["children"][0]["slot"]["placeholder"]["default"], "例如：管理员"
        )
        self.assertIn("可选", desc_field["children"][0]["slot"]["placeholder"]["default"])

    def test_the_users_tab_is_first_and_is_the_default(self) -> None:
        _, _, page = self._draw("alice", tab=None)
        tabs = self._node(page, "rbac-tabs")
        self.assertIsNotNone(tabs)
        buttons = [child for child in tabs["children"] if child.get("type") == "loom"]
        labels = []
        active = []
        for item in buttons:
            button = next(c for c in item["children"] if c.get("type") == "button")
            label = button["slot"]["value"]["default"]
            labels.append(label)
            if "is-active" in (button.get("attrs") or {}).get("class", []):
                active.append(label)
        self.assertEqual(labels, ["用户", "角色"])
        self.assertEqual(active, ["用户"])

    def test_other_users_get_a_read_only_page(self) -> None:
        _, _, page = self._draw("bob")
        texts = all_texts(page)
        self.assertNotIn("技能权限（RBAC）", texts)
        self.assertFalse(any("创建角色" in text for text in texts))
        self.assertTrue(any("只读" in text for text in texts))

    def test_a_non_admin_cannot_create_a_role(self) -> None:
        app, device, _ = self._draw("bob", admin=True)
        source = _source({"a"})

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        before = source.version()
        ctx = app.context(device)
        run_sync(create_role(ctx, {"data": {"role": "admin2"}}))
        self.assertEqual(source.version(), before)
        notes = [
            op["data"]
            for frame in device.frames
            for op in frame
            if op.get("action") == "set" and op.get("slot") == NOTE_SLOT
        ]
        self.assertTrue(any("管理员权限" in str(note) for note in notes))

    def test_create_role_stores_optional_description_and_update_delete_work(self) -> None:
        app, device, _ = self._draw("alice")
        source = _source({"a"}, user="alice", role="dev")

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        run_sync(rbac_state.source(app.hooks))
        ctx = app.context(device)
        run_sync(create_role(ctx, {"data": {"name": "qa", "description": "测试角色"}}))
        self.assertIn("qa", source.snapshot().roles)
        self.assertEqual(source.snapshot().roles["qa"].description, "测试角色")
        run_sync(create_role(ctx, {"data": {"name": "empty"}}))
        self.assertEqual(source.snapshot().roles["empty"].description, "")
        run_sync(update_role(ctx, {"data": {"role_id": "qa", "name": "质量", "description": "改了"}}))
        self.assertEqual(source.snapshot().roles["qa"].name, "质量")
        self.assertEqual(source.snapshot().roles["qa"].allow, frozenset())
        run_sync(delete_role(ctx, {"data": {"role_id": "qa"}}))
        self.assertNotIn("qa", source.snapshot().roles)

    def test_users_tab_draws_the_org_tree_with_removable_role_chips_and_add_menu(self) -> None:
        app, device, _ = self._draw("alice")
        source = _source({"a"}, user="alice", role="dev")
        source.create_role("ops", "运维")
        source.add_group(Group(id="root", name="总部"))
        source.add_group(Group(id="team", parent="root", name="研发"))
        source.assign_group_role("team", "dev")

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        run_sync(rbac_state.source(app.hooks))
        device.data["rbac_tab"] = "users"

        async def draw() -> None:
            app.hooks._loop = asyncio.get_running_loop()
            await app._draw(device)

        run_sync(draw())
        page = None
        for frame in device.frames:
            for op in frame:
                if op.get("action") == "set" and op.get("slot") == "routes":
                    page = op["data"]
        assert page is not None
        tree = self._node(page, "rbac-org-tree")
        self.assertIsNotNone(tree)
        self.assertTrue(tree["attrs"]["tree"])
        entries = {entry["path"]: entry for entry in self._tree_entries(tree)}
        self.assertEqual(len(entries), 2)
        texts = all_texts(page)
        self.assertIn("总部", texts)
        self.assertIn("研发", texts)
        self.assertIn("dev", texts)
        loom = self._node(page, "rbac-group-roles-2")
        self.assertIsNotNone(loom)
        self.assertEqual(loom["type"], "loom")
        self.assertFalse(loom["attrs"].get("box"))
        self.assertEqual(
            loom["attrs"]["class"],
            ["chips", "round", "rx-rbac-role-loom"],
        )
        chips = [child for child in loom["children"] if child.get("type") == "chips"]
        self.assertEqual(len(chips), 1)
        self.assertEqual(chips[0]["attrs"]["role"], "removable")
        self.assertEqual(chips[0]["slot"]["value"]["default"], "dev")
        self.assertIn("remove", loom["dest"])
        remove_name = loom["dest"]["remove"]["name"]
        run_sync(app.dests.dispatch(device, {"dest": remove_name, "data": {"index": 0}}))
        self.assertNotIn("dev", source._group_roles.get("team", set()))

        # The root row's + chooser is a folded picker with the remaining roles as default rows.
        picker = self._node(page, "rbac-group-add-1")
        self.assertIsNotNone(picker)
        self.assertEqual(picker["type"], "picker")
        self.assertTrue(picker["attrs"]["expand"])
        self.assertEqual(picker["tag"], "role")
        self.assertIn("rx-rbac-role-picker", picker["attrs"]["class"])
        options = {child["slot"]["value"]["default"]: child["id"] for child in picker["children"]}
        self.assertIn("dev", options)
        add_loom = self._node(page, "rbac-group-add-loom-1")
        self.assertIsNotNone(add_loom)
        add_name = add_loom["dest"]["value"]["name"]
        run_sync(app.dests.dispatch(device, {"dest": add_name, "data": {"role": options["dev"]}}))
        self.assertIn("dev", source._group_roles.get("root", set()))

    def _tree_entries(self, tree: dict[str, Any]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item)
                return
            if not isinstance(node, dict):
                return
            if node.get("type") == "entry" and isinstance(node.get("id"), str):
                found.append({"path": node["id"], "node": node})
            walk(node.get("children") or [])

        walk(tree)
        return found

    def _node(self, page: Any, node_id: str) -> dict[str, Any] | None:
        found: list[dict[str, Any]] = []

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item)
                return
            if not isinstance(node, dict):
                return
            if node.get("id") == node_id:
                found.append(node)
            walk(node.get("children") or [])

        walk(page)
        return found[0] if found else None

    def _page_with_catalog(self, *, grants: set[str], catalog: list[str]):
        app = _register_extension(admin_users=["alice"])
        source = _source(grants, user="alice", role="dev")

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)

        async def skills(ctx):
            return [SkillSpec(name=name) for name in catalog]

        app.hooks.add("skill.catalog", skills, ext="test", exclusive=True)
        run_sync(rbac_state.source(app.hooks))
        device = FakeDevice(path=PAGE, app=app)
        device.data["user"] = "alice"
        device.data["rbac_tab"] = "roles"

        async def draw() -> None:
            # The page handler runs off the loop and asks the blocking bridge; the bridge needs
            # the loop captured by an async dispatch first (a real app captures it at startup).
            app.hooks._loop = asyncio.get_running_loop()
            await app._draw(device)

        run_sync(draw())
        page = None
        for frame in device.frames:
            for op in frame:
                if op.get("action") == "set" and op.get("slot") == "routes":
                    page = op["data"]
        assert page is not None
        return app, device, page, source

    def test_a_role_is_a_list_row_and_editing_opens_its_skill_tree(self) -> None:
        app, device, page, _ = self._page_with_catalog(
            grants={"frontend/react"},
            catalog=["frontend/react", "frontend/vue", "backend"],
        )
        row = self._node(page, "rbac-role-dev")
        self.assertIsNotNone(row, "each role is a list row")
        self.assertNotIn("open", row.get("attrs") or {})
        self.assertIsNone(self._node(page, "rbac-role-editor"))
        device.data["rbac_edit_role"] = "dev"

        async def redraw() -> None:
            app.hooks._loop = asyncio.get_running_loop()
            await app._draw(device)

        run_sync(redraw())
        page = None
        for frame in device.frames:
            for op in frame:
                if op.get("action") == "set" and op.get("slot") == "routes":
                    page = op["data"]
        assert page is not None
        editor = self._node(page, "rbac-role-editor")
        self.assertIsNotNone(editor)
        tree = self._node(page, "rbac-role-tree-dev")
        self.assertIsNotNone(tree)
        self.assertEqual(tree["type"], "tiles")
        self.assertTrue(tree["attrs"]["tree"])
        self.assertEqual(tree["attrs"]["check"], "$.children.0.value")
        self.assertIn("check", tree["dest"], "tree check gestures land on dest.check")
        self.assertNotIn("value", tree["dest"])
        entries = {child["id"]: child for child in tree.get("children") or []}
        self.assertEqual(sorted(entries), ["backend", "frontend", "frontend/react", "frontend/vue"])
        checked = {
            path for path, entry in entries.items()
            if entry.get("children") and entry["children"][0].get("type") == "payload" and entry["children"][0].get("value") is True
        }
        self.assertEqual(checked, {"frontend/react"}, "the checkbox reflects the role's current grants")

    def test_the_role_title_toggles_the_editor_and_the_row_has_one_delete(self) -> None:
        _, _, page, _ = self._page_with_catalog(grants=set(), catalog=["backend"])
        row = self._node(page, "rbac-role-dev")
        self.assertIsNotNone(row)
        self.assertIsNone(self._node(page, "rbac-role-edit-dev"), "no separate edit button")
        self.assertIsNotNone(self._node(page, "rbac-role-toggle-dev"), "title is the toggle")
        self.assertIsNotNone(self._node(page, "rbac-role-delete-dev"))
        self.assertIsNone(self._node(page, "rbac-role-editor"))

    def test_provider_tree_rows_are_used_and_checked_without_an_op_field(self) -> None:
        app, device, page, source = self._page_with_catalog(
            grants=set(),
            catalog=["frontend/react", "backend/api"],
        )
        ctx = app.context(device)
        from unittest import mock

        from reskill.extensions.skill_rbac import page as page_module

        rows = [
            {"id": "skills", "label": "skills", "skill": None},
            {"id": "skills/frontend", "label": "frontend", "skill": "frontend/react"},
            {"id": "skills/backend", "label": "backend", "skill": "backend/api"},
        ]
        with mock.patch.object(page_module, "_catalog_tree", return_value=rows):
            self.assertFalse(
                page_module.apply_check(
                    ctx, "dev", {"op": "check", "path": "skills/frontend", "state": "T"}
                ),
                "the retired op field is refused",
            )
            applied = page_module.apply_check(
                ctx, "dev", {"path": "skills/frontend", "state": "T"}
            )
        self.assertTrue(applied, "fluxen tree check payload has no op field")
        self.assertEqual(set(source.snapshot().roles["dev"].allow), {"frontend/react"})

    def test_the_catalog_tree_is_not_shown_to_non_admins(self) -> None:
        _, _, page = self._draw("bob")
        self.assertIsNone(self._node(page, "rbac-role-tree-dev"))
        self.assertIsNone(self._node(page, "rbac-role-editor"))

    def test_checking_a_directory_node_grants_and_revokes_every_skill_under_it(self) -> None:
        from unittest import mock

        from reskill.extensions.skill_rbac import page as page_module

        app = _register_extension(admin_users=["alice"])
        source = _source(set(), user="alice", role="dev")

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        run_sync(rbac_state.source(app.hooks))
        device = FakeDevice(path=PAGE, app=app)
        device.data["user"] = "alice"
        ctx = app.context(device)
        names = ["frontend/react", "frontend/vue", "backend"]
        with mock.patch.object(page_module, "_catalog_names", return_value=names):
            self.assertTrue(page_module.apply_check(ctx, "dev", {"path": "frontend", "state": "T"}))
            self.assertEqual(set(source.snapshot().roles["dev"].allow), {"frontend/react", "frontend/vue"})
            self.assertTrue(page_module.apply_check(ctx, "dev", {"path": "frontend", "state": "F"}))
            self.assertEqual(set(source.snapshot().roles["dev"].allow), set())
            self.assertFalse(
                page_module.apply_check(ctx, "dev", {"path": "backend", "state": "F"}),
                "removing an ungranted skill changes nothing",
            )

    def test_startup_warm_resolves_the_source_before_the_first_visit(self) -> None:
        app = _register_extension(admin_users=["alice"])
        source = _source({"a"})

        async def provider():
            return source

        app.hooks.add("rbac.source", provider, ext="test", exclusive=True)
        for hook in app._startup:
            run_sync(hook())
        device = FakeDevice(path=PAGE, app=app)
        device.data["user"] = "alice"
        run_sync(app._draw(device))
        summaries = [
            " ".join(all_texts(op["data"]))
            for frame in device.frames
            for op in frame
            if op.get("action") == "set" and op.get("slot") == STATE_SLOT
        ]
        self.assertTrue(summaries)
        self.assertNotIn("未加载", summaries[-1])
        self.assertIn("memory", summaries[-1])
        self.assertIn("角色：1", summaries[-1])


class TestCatalogAdminView(unittest.TestCase):
    """`skill.catalog` with `context=None` is the admin view: the raw provider catalog, unfiltered."""

    def setUp(self) -> None:
        rbac_state.reset_state()
        self.tmp = tempfile.TemporaryDirectory(prefix="rbac-catalog-")
        root = Path(self.tmp.name) / "skills"
        _write_skill(root / "frontend" / "react", "ui components")
        _write_skill(root / "backend", "api service")
        self.app = fresh_app()
        register(self.app, "skill_rbac", config={"admin_users": ["alice"]})
        register(self.app, "skills_tree", config={"paths": [str(root)], "index_path": ":memory:"})
        source = _source({"frontend/react"})

        async def provider():
            return source

        self.app.hooks.add("rbac.source", provider, ext="test", exclusive=True)

    def tearDown(self) -> None:
        rbac_state.reset_state()
        self.tmp.cleanup()

    def _catalog(self, ctx: Any) -> set[str]:
        async def call():
            return await self.app.hooks.dispatch("skill.catalog", ctx)

        groups = run_sync(call())
        return {spec.name for group in groups or [] for spec in group or []}

    def test_the_provider_tree_rows_are_unwrapped_and_keep_directories(self) -> None:
        from types import SimpleNamespace
        from unittest import mock

        from reskill.extensions.skill_rbac import page as page_module

        async def fetch():
            return await self.app.hooks.dispatch("skill.tree", None)

        results = run_sync(fetch())
        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], list)
        ctx = SimpleNamespace(
            app=SimpleNamespace(
                hooks=SimpleNamespace(
                    dispatch_blocking=mock.Mock(return_value=results)
                )
            )
        )
        rows = page_module._catalog_tree(ctx)
        self.assertEqual(
            [row["id"] for row in rows],
            ["skills", "skills/backend", "skills/frontend", "skills/frontend/react"],
        )
        self.assertEqual(
            [row["skill"] for row in rows],
            [None, "backend", None, "frontend/react"],
        )

    def test_a_request_is_filtered_and_the_admin_view_is_the_raw_catalog(self) -> None:
        request = AgentContext(user_id="alice", session_id="s1")
        self.assertEqual(self._catalog(request), {"frontend/react"})
        self.assertEqual(self._catalog(None), {"frontend/react", "backend"})


if __name__ == "__main__":
    unittest.main()
