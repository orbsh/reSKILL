"""Tree skill provider: hierarchy, prompt shape, BM25 discovery, and dynamic loading."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from reskill.core.ext.skill import SkillNotFound
from reskill.extensions.skills_tree.provider import (
    AmbiguousSkill,
    SkillsTreeProvider,
)


def _write_skill(path: Path, description: str, body: str = "") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(
        f"---\ndescription: {description}\n---\n{body or f'# {path.name}'}\n",
        encoding="utf-8",
    )


class TestSkillsTree(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "skills"
        _write_skill(self.root / "frontend", "Frontend project skills", "# Frontend")
        _write_skill(self.root / "backend", "Backend project skills", "# Backend")

        react = self.root / "frontend" / "react"
        _write_skill(react, "React UI development with hooks", "# React\nUse hooks.")
        (react / "scripts").mkdir()
        (react / "scripts" / "run.py").write_text("print('react')", encoding="utf-8")
        (react / "references").mkdir()
        (react / "references" / "guide.md").write_text("react guide", encoding="utf-8")

        _write_skill(self.root / "frontend" / "excel", "Excel 表格数据分析与透视表")
        _write_skill(self.root / "backend" / "api", "REST API design")
        _write_skill(self.root / "misc" / "tool", "Miscellaneous tools")
        _write_skill(self.root / "backend" / "duplicate" / "react", "Server-side renderer")

        # More than the old eight-level default: the tree must not have a fixed depth limit.
        deep = self.root
        for name in ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine"):
            deep = deep / name
        _write_skill(deep / "leaf", "A deeply nested leaf")

        self.provider = SkillsTreeProvider(
            [str(self.root)],
            index_path=str(Path(self._tmp.name) / "index.sqlite3"),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_prompt_shows_branch_descriptions_and_leaf_names(self) -> None:
        prompt = self.provider.system_prompt_snippet()
        self.assertIn("Frontend project skills", prompt)
        self.assertIn("Backend project skills", prompt)
        self.assertIn("- frontend", prompt)
        self.assertIn("  - react", prompt)
        self.assertNotIn("React UI development with hooks", prompt)
        self.assertNotIn("Excel 表格", prompt)
        self.assertNotIn("REST API design", prompt)
        self.assertIn("- misc", prompt)
        self.assertIn("  - tool", prompt)

    def test_catalog_uses_tree_paths_and_unlimited_depth(self) -> None:
        names = [spec.name for spec in self.provider.catalog()]
        self.assertIn("frontend/react", names)
        self.assertIn("frontend/excel", names)
        self.assertIn("backend/api", names)
        self.assertIn(
            "one/two/three/four/five/six/seven/eight/nine/leaf",
            names,
        )

    def test_bm25_search_and_short_query_fallback(self) -> None:
        self.assertEqual(self.provider.search("React hooks")[0]["skill_name"], "frontend/react")
        self.assertEqual(
            self.provider.search("Excel 表格数据分析")[0]["skill_name"],
            "frontend/excel",
        )
        # trigram needs three characters; short Chinese words fall back to memory matching.
        self.assertEqual(self.provider.search("表格")[0]["skill_name"], "frontend/excel")

    def test_index_file_is_created(self) -> None:
        self.provider.build()
        self.assertTrue((Path(self._tmp.name) / "index.sqlite3").is_file())

    def test_load_by_path_and_unique_label(self) -> None:
        self.assertIn("Use hooks", self.provider.load("frontend/react", "instructions"))
        self.assertEqual(self.provider.load("api", "instructions"), "# api")
        self.assertEqual(
            self.provider.load("frontend/react", "reference", "guide.md"),
            "react guide",
        )
        self.assertIn("print", self.provider.load("frontend/react", "source", "run.py"))

    def test_leaf_label_ambiguity(self) -> None:
        with self.assertRaises(AmbiguousSkill) as raised:
            self.provider.get("react")
        self.assertEqual(
            raised.exception.candidates,
            ["backend/duplicate/react", "frontend/react"],
        )

    def test_discover_tool_returns_candidates(self) -> None:
        tools = {tool.name: tool for tool in self.provider.tool_specs(None)}
        payload = json.loads(tools["discover_skills"].handler({"query": "Excel 表格"}))
        self.assertEqual(payload["candidates"][0]["skill_name"], "frontend/excel")
        self.assertGreaterEqual(payload["total_leaves"], 5)

    def test_unknown_skill(self) -> None:
        with self.assertRaises(SkillNotFound):
            self.provider.get("missing")

    def test_python_leaf_uses_the_python_format(self) -> None:
        leaf = self.root / "python_leaf"
        leaf.mkdir(parents=True)
        (leaf / "skill.py").write_text(
            'from reskill.skills import Skill, entry\n\nclass PythonLeaf(Skill):\n    """Python leaf."""\n\n    @entry\n    def greet(self) -> str:\n        return "hi"\n',
            encoding="utf-8",
        )
        provider = SkillsTreeProvider(
            [str(self.root)],
            index_path=str(Path(self._tmp.name) / "python-index.sqlite3"),
        )
        spec = {item.name: item for item in provider.catalog()}["python_leaf"]
        self.assertEqual(spec.format, "python")
        self.assertEqual(spec.scripts, ["greet"])
