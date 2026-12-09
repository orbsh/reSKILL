"""The template permission extension and the provider's per-request projection."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from reskill.app import build_app
from reskill.core.ext.hooks import register_hook, reset_hooks
from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.extensions.skill_filter.page import STATE_SLOT
from reskill.extensions.skill_filter.page import allow as allow_skill
from reskill.extensions.skill_filter.page import deny as deny_skill
from reskill.extensions.skill_filter.store import STORE
from reskill.extensions.skills_tree.provider import SkillsTreeProvider
from reskill.skills.access import visible_names
from tests.fakes import FakeDevice, all_texts, run_sync


def _write_skill(path: Path, description: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(
        f"---\ndescription: {description}\n---\n# {path.name}\n",
        encoding="utf-8",
    )


class TestVisibleNames(unittest.TestCase):
    def setUp(self) -> None:
        reset_hooks()

    def tearDown(self) -> None:
        reset_hooks()

    def test_no_filter_shows_everything(self) -> None:
        specs = [SkillSpec(name="a"), SkillSpec(name="b")]
        self.assertEqual(asyncio.run(visible_names(None, specs)), {"a", "b"})

    def test_filters_intersect_and_none_abstains(self) -> None:
        async def only_a(ev):
            return {"a"}

        async def no_opinion(ev):
            return None

        register_hook("skill.filter", only_a, ext="one")
        register_hook("skill.filter", no_opinion, ext="two")
        specs = [SkillSpec(name="a"), SkillSpec(name="b")]
        self.assertEqual(asyncio.run(visible_names(None, specs)), {"a"})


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


class TestPermissionPage(unittest.TestCase):
    def setUp(self) -> None:
        STORE._allowed.clear()

    def tearDown(self) -> None:
        STORE._allowed.clear()

    def test_the_template_page_is_drawn_and_uses_the_authenticated_user(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/skill-permissions", app=app)
        device.data["user"] = "alice"
        run_sync(app._draw(device))

        page = None
        for frame in device.frames:
            for op in frame:
                if op.get("action") == "set" and op.get("slot") == "routes":
                    page = op["data"]
        assert page is not None
        texts = all_texts(page)
        self.assertIn("技能权限", texts)
        self.assertIn("用户：alice", texts)
        states = [
            op["data"]
            for frame in device.frames
            for op in frame
            if op.get("action") == "set" and op.get("slot") == STATE_SLOT
        ]
        self.assertTrue(any("未设置：默认全部允许" in str(state) for state in states))

    def test_page_actions_change_the_in_memory_store(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/skill-permissions", app=app)
        device.data["user"] = "alice"
        run_sync(app._draw(device))
        ctx = app.context(device)

        STORE.set_allowed("alice", {"frontend/react"})
        run_sync(allow_skill(ctx, {"data": {"skill": "frontend/react"}}))
        self.assertEqual(STORE.allowed("alice"), {"frontend/react"})

        run_sync(deny_skill(ctx, {"data": {"skill": "frontend/react"}}))
        self.assertEqual(STORE.allowed("alice"), set())


if __name__ == "__main__":
    unittest.main()
