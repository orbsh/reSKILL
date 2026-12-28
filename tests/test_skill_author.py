"""skill_author: personal store, authoring tools and provider overlay."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from reskill.core.context import AgentContext
from reskill.extensions.skill_author.contract import SkillBundle
from reskill.extensions.skill_author.db_store import SQLiteUserSkillStore
from reskill.extensions.skill_author.file_store import FileUserSkillStore
from reskill.extensions.skill_author.service import SkillAuthorService
from tests.fakes import run_sync
from tests.harness import fresh_app, register

SKILL_MD = """---
description: 做某件事的流程
generated: true
---

# 流程

步骤一。
"""


class StoreParityCase(unittest.TestCase):
    def _store(self, backend: str):
        root = Path(self._tmp.name)
        if backend == "file":
            return FileUserSkillStore(str(root / "user-skills"))
        return SQLiteUserSkillStore(str(root / "skills.sqlite3"))

    def setUp(self) -> None:
        self._old = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)

    def tearDown(self) -> None:
        os.chdir(self._old)
        self._tmp.cleanup()

    def test_file_and_sqlite_are_peers(self) -> None:
        for backend in ("file", "sqlite"):
            store = self._store(backend)
            changes: list = []
            unsubscribe = store.subscribe(changes.append)
            bundle = SkillBundle(
                name="flow",
                description="做某件事的流程",
                files={"SKILL.md": SKILL_MD, "references/detail.md": "细节"},
            )
            summary = store.put("alice", "flow", bundle)
            self.assertEqual(summary.name, "flow")
            self.assertEqual(store.revision("alice"), 1)
            self.assertEqual(store.list("alice")[0].name, "flow")
            self.assertEqual(store.get("alice", "flow").files["SKILL.md"], SKILL_MD)
            self.assertEqual(store.list("bob"), [])
            self.assertIsNone(store.get("bob", "flow"))
            self.assertEqual(changes[-1].kind, "created")
            updated = store.put(
                "alice",
                "flow",
                SkillBundle(name="flow", description="改", files={"SKILL.md": SKILL_MD}),
            )
            self.assertEqual(updated.revision, 2)
            self.assertEqual(changes[-1].kind, "updated")
            self.assertTrue(store.delete("alice", "flow"))
            self.assertEqual(changes[-1].kind, "deleted")
            self.assertEqual(store.list("alice"), [])
            unsubscribe()
            if hasattr(store, "close"):
                store.close()

    def test_file_backend_uses_separate_owner_directory_and_rejects_escape(self) -> None:
        store = FileUserSkillStore(str(Path(self._tmp.name) / "user-skills"))
        store.put(
            "alice",
            "flow",
            SkillBundle(name="flow", description="d", files={"SKILL.md": SKILL_MD}),
        )
        self.assertTrue(
            (Path(self._tmp.name) / "user-skills" / "alice" / "flow" / "SKILL.md").is_file()
        )
        with self.assertRaises(ValueError):
            store.put("alice", "../escape", SkillBundle(name="../escape", description="d", files={"SKILL.md": SKILL_MD}))
        with self.assertRaises(ValueError):
            store.put("alice", "flow", SkillBundle(name="flow", description="d", files={"../x": "x", "SKILL.md": SKILL_MD}))


class AuthorExtensionCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.root = str(Path(self._tmp.name) / "user-skills")
        self.app = fresh_app()
        register(self.app, "skill_author", config={"backend": "file", "root": self.root, "writers": ["alice"]})
        register(self.app, "skills_tree", config={"paths": []})

    def tearDown(self) -> None:
        os.chdir(self._old)
        self._tmp.cleanup()

    def _tools(self, user: str, session: str = "s1"):
        context = AgentContext(user_id=user, session_id=session)

        async def call():
            return await self.app.hooks.dispatch("llm.tools", context, None, "hello")

        return {
            item.name: item
            for group in run_sync(call())
            for item in (group or [])
        }

    def _catalog(self, user: str):
        context = AgentContext(user_id=user, session_id="s1")

        async def call():
            return await self.app.hooks.dispatch("skill.catalog", context)

        groups = run_sync(call())
        out = []
        for group in groups or []:
            out.extend(group or [])
        return out

    def test_create_patch_delete_reference_and_provider_visibility(self) -> None:
        tools = self._tools("alice")
        created = json.loads(
            tools["create_skill"].handler(
                {"name": "flow", "description": "做流程", "instructions": "# 步骤\n\n先看文件。"}
            )
        )
        self.assertTrue(created["ok"])
        self.assertEqual(created["name"], "personal/flow")
        self.assertTrue(Path(self.root, "alice", "flow", "SKILL.md").is_file())

        specs = self._catalog("alice")
        names = [spec.name for spec in specs]
        self.assertIn("personal/flow", names)
        self.assertNotIn("personal/flow", [spec.name for spec in self._catalog("bob")])

        loaded = self._tools("alice")["get_skill_instructions"].handler(
            {"skill_name": "personal/flow"}
        )
        self.assertIn("先看文件", loaded)
        self.assertNotIn("get_skill_instructions", self._tools("bob"))
        unknown = json.loads(
            self._tools("alice")["get_skill_instructions"].handler(
                {"skill_name": "personal/missing"}
            )
        )
        self.assertIn("error", unknown)

        patched = json.loads(
            tools["patch_skill"].handler(
                {"name": "flow", "old_text": "先看文件", "new_text": "先检查目录"}
            )
        )
        self.assertTrue(patched["ok"])
        self.assertIn(
            "先检查目录",
            self._tools("alice")["get_skill_instructions"].handler({"skill_name": "personal/flow"}),
        )

        ref = json.loads(
            tools["write_skill_reference"].handler(
                {"name": "flow", "reference_path": "details.md", "content": "参考资料"}
            )
        )
        self.assertTrue(ref["ok"])
        self.assertIn(
            "参考资料",
            self._tools("alice")["get_skill_reference"].handler(
                {"skill_name": "personal/flow", "reference_path": "details.md"}
            ),
        )

        deleted = json.loads(tools["delete_skill"].handler({"name": "flow"}))
        self.assertTrue(deleted["ok"])
        self.assertEqual(self._catalog("alice"), [])

    def test_writer_permission_and_instruction_only(self) -> None:
        self.assertEqual(len(self._tools("bob")), 0)
        service = SkillAuthorService(
            FileUserSkillStore(self.root),
            ["alice"],
        )
        with self.assertRaises(PermissionError):
            service.create("bob", "x", "d", "body")
        tool = self._tools("alice")["create_skill"]
        error = json.loads(tool.handler({"name": "x", "description": "d", "instructions": ""}))
        self.assertIn("error", error)
        created = service.create("alice", "x", "d", "body")
        self.assertEqual(created.name, "x")
        patched = service.patch("alice", "x", "body", "other")
        self.assertEqual(patched.name, "x")

    def test_require_generated_marker_for_patch_and_delete(self) -> None:
        service = SkillAuthorService(FileUserSkillStore(self.root), ["alice"])
        store = FileUserSkillStore(self.root)
        store.put(
            "alice",
            "hand",
            SkillBundle(
                name="hand",
                description="d",
                files={"SKILL.md": "---\ndescription: d\n---\n\nhand text\n"},
            ),
        )
        with self.assertRaises(PermissionError):
            service.patch("alice", "hand", "hand text", "changed")
        with self.assertRaises(PermissionError):
            service.delete("alice", "hand")


if __name__ == "__main__":
    unittest.main()
