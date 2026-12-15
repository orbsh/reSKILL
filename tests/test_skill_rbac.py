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

from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.extensions.skill_rbac import state as rbac_state
from reskill.extensions.skill_rbac.page import NOTE_SLOT, PAGE, STATE_SLOT, create_role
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

    def _draw(self, user: str, *, admin: bool = True):
        app = _register_extension(admin_users=["alice"] if admin else [])
        device = FakeDevice(path=PAGE, app=app)
        device.data["user"] = user
        run_sync(app._draw(device))
        page = None
        for frame in device.frames:
            for op in frame:
                if op.get("action") == "set" and op.get("slot") == "routes":
                    page = op["data"]
        assert page is not None
        return app, device, page

    def test_admin_sees_the_edit_forms(self) -> None:
        _, _, page = self._draw("alice")
        texts = all_texts(page)
        self.assertIn("技能权限（RBAC）", texts)
        self.assertIn("创建角色", texts)
        self.assertNotIn("只读", texts)

    def test_other_users_get_a_read_only_page(self) -> None:
        _, _, page = self._draw("bob")
        texts = all_texts(page)
        self.assertIn("技能权限（RBAC）", texts)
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


if __name__ == "__main__":
    unittest.main()
