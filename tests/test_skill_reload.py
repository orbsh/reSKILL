"""Targeted skill reload: only the changed skill directory is reloaded."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from reskill.hooks import FileChange
from reskill.skills import (
    ClassicSkillFormat,
    PythonSkillFormat,
    SkillsProvider,
    register_skill_format,
    reset_skill_formats,
)
from tests.harness import fresh_app, register


@contextlib.contextmanager
def _pushd(path: Path):
    previous = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def _write_python(directory: Path, version: str, island: bool = False) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    island_code = ""
    if island:
        island_code = f'''
    @island("reload_card")
    def card(self, scope, props):
        return {{"version": "{version}"}}
'''
    (directory / "skill.py").write_text(
        f'''"""Reload {version}."""

from reskill.skills import Skill, entry, island


class ReloadSkill(Skill):
    """Reload test skill {version}."""

    @entry
    def value(self) -> str:
        """Return the current version."""
        return "{version}"
{island_code}
''',
        encoding="utf-8",
    )


def _write_classic(directory: Path, description: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\ndescription: {description}\n---\n# {description}\n",
        encoding="utf-8",
    )


class TestFlatProviderReload(unittest.TestCase):
    def setUp(self) -> None:
        reset_skill_formats()
        register_skill_format(PythonSkillFormat())
        register_skill_format(ClassicSkillFormat())
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "skills"
        self.root.mkdir()
        _write_python(self.root / "alpha", "v1")
        _write_python(self.root / "beta", "unchanged")
        self._cwd = _pushd(self.base)
        self._cwd.__enter__()

    def tearDown(self) -> None:
        self._cwd.__exit__(None, None, None)
        self._tmp.cleanup()
        reset_skill_formats()

    def test_reloads_only_the_changed_skill(self) -> None:
        provider = SkillsProvider(["skills"])
        provider.build()
        alpha_before = provider.get("alpha")
        beta_before = provider.get("beta")

        _write_python(self.root / "alpha", "version-two")
        reloaded = provider.reload_changes(
            (FileChange(path="skills/alpha/skill.py", kind="modified"),)
        )

        self.assertEqual(reloaded, ["alpha"])
        alpha_after = provider.get("alpha")
        self.assertIsNot(alpha_after, alpha_before)
        self.assertIs(provider.get("beta"), beta_before)
        result = provider.execute_sync(
            skill="alpha", script="value", args=[], params={}, context=None
        )
        self.assertEqual(result["data"], "version-two")

    def test_new_reference_and_asset_trigger_reload(self) -> None:
        provider = SkillsProvider(["skills"])
        provider.build()
        references = self.root / "alpha" / "references"
        references.mkdir()
        (references / "guide.md").write_text("guide", encoding="utf-8")
        reloaded = provider.reload_changes(
            (FileChange(path="skills/alpha/references/guide.md", kind="created"),)
        )
        self.assertEqual(reloaded, ["alpha"])
        self.assertEqual(provider.get("alpha").spec.references, ["guide.md"])

    def test_added_and_deleted_skill_directories(self) -> None:
        provider = SkillsProvider(["skills"])
        provider.build()
        _write_python(self.root / "gamma", "v1")
        reloaded = provider.reload_changes(
            (FileChange(path="skills/gamma/skill.py", kind="created"),)
        )
        self.assertEqual(reloaded, ["gamma"])
        self.assertIn("gamma", [spec.name for spec in provider.catalog()])

        shutil.rmtree(self.root / "gamma")
        reloaded = provider.reload_changes(
            (FileChange(path="skills/gamma/skill.py", kind="deleted"),)
        )
        self.assertEqual(reloaded, ["gamma"])
        self.assertNotIn("gamma", [spec.name for spec in provider.catalog()])

    def test_invalid_change_keeps_the_previous_version(self) -> None:
        provider = SkillsProvider(["skills"])
        provider.build()
        old = provider.get("alpha")
        (self.root / "alpha" / "skill.py").write_text("class Broken(:\n", encoding="utf-8")
        reloaded = provider.reload_changes(
            (FileChange(path="skills/alpha/skill.py", kind="modified"),)
        )
        self.assertEqual(reloaded, [])
        self.assertIs(provider.get("alpha"), old)
        self.assertTrue(provider.errors)

    def test_python_reload_replaces_the_skill_island_without_a_duplicate_error(self) -> None:
        _write_python(self.root / "island_skill", "island-one", island=True)
        app = fresh_app()
        register(app, "skills", config={"paths": ["skills"]})
        first = app.islands["reload_card"]

        _write_python(self.root / "island_skill", "island-two-version", island=True)
        asyncio.run(
            app.hooks.file.changed[(FileChange(path="skills/island_skill/skill.py", kind="modified"),)]
        )
        self.assertIsNot(app.islands["reload_card"], first)


class TestTreeProviderReload(unittest.TestCase):
    def setUp(self) -> None:
        reset_skill_formats()
        register_skill_format(PythonSkillFormat())
        register_skill_format(ClassicSkillFormat())
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "skills"
        self.root.mkdir()
        _write_classic(self.root / "frontend", "Frontend old")
        _write_classic(self.root / "frontend" / "react", "React old")
        _write_classic(self.root / "backend", "Backend old")
        self._cwd = _pushd(self.base)
        self._cwd.__enter__()

    def tearDown(self) -> None:
        self._cwd.__exit__(None, None, None)
        self._tmp.cleanup()
        reset_skill_formats()

    def test_reloads_a_leaf_and_updates_prompt_and_index(self) -> None:
        from reskill.extensions.skills_tree.provider import SkillsTreeProvider

        provider = SkillsTreeProvider(
            ["skills"],
            index_path=str(self.base / "index.sqlite3"),
        )
        provider.build()
        unchanged = provider.get("backend")
        _write_classic(self.root / "frontend" / "react", "React rewritten")
        reloaded = provider.reload_changes(
            (FileChange(path="skills/frontend/react/SKILL.md", kind="modified"),)
        )
        self.assertEqual(reloaded, ["frontend/react"])
        self.assertIs(provider.get("backend"), unchanged)
        self.assertEqual(provider.get("frontend/react").spec.description, "React rewritten")
        self.assertIn("React rewritten", provider.load("frontend/react", "instructions"))
        self.assertEqual(provider.search("React rewritten")[0]["skill_name"], "frontend/react")

    def test_branch_description_reload_and_leaf_add_remove(self) -> None:
        from reskill.extensions.skills_tree.provider import SkillsTreeProvider

        provider = SkillsTreeProvider(
            ["skills"],
            index_path=str(self.base / "index.sqlite3"),
        )
        provider.build()
        _write_classic(self.root / "frontend", "Frontend new branch")
        provider.reload_changes(
            (FileChange(path="skills/frontend/SKILL.md", kind="modified"),)
        )
        self.assertIn("Frontend new branch", provider.system_prompt_snippet())

        _write_classic(self.root / "frontend" / "excel", "Excel new")
        provider.reload_changes(
            (FileChange(path="skills/frontend/excel/SKILL.md", kind="created"),)
        )
        self.assertIn("frontend/excel", [spec.name for spec in provider.catalog()])

        shutil.rmtree(self.root / "frontend" / "excel")
        provider.reload_changes(
            (FileChange(path="skills/frontend/excel/SKILL.md", kind="deleted"),)
        )
        self.assertNotIn("frontend/excel", [spec.name for spec in provider.catalog()])


if __name__ == "__main__":
    unittest.main()
