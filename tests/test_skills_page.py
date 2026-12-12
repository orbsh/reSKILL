"""The skills pages: the catalog as an indented tree, one body behind a click."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from reskill.app import build_app
from tests.fakes import FakeDevice, all_ids, run_sync

SKILL = """---
name: fractal
description: 一个测试技能
---

正文第一行
第二行
"""


class TestSkillsPages(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name) / "skills"
        (root / "note-taking" / "fractal").mkdir(parents=True)
        (root / "note-taking" / "fractal" / "SKILL.md").write_text(SKILL, encoding="utf-8")
        # The tree provider reads `skills/` relative to the process, so the test owns the cwd — and
        # its sqlite index lands in the same scratch directory.
        self.home = os.getcwd()
        os.chdir(self.tmp.name)
        self.app = build_app(auth=False)

    def tearDown(self) -> None:
        os.chdir(self.home)
        self.tmp.cleanup()

    def _draw(self, path: str) -> FakeDevice:
        device = FakeDevice(path=path, app=self.app)
        device.data["user"] = "u1"
        run_sync(self.app._draw(device))
        return device

    def _ids(self, device: FakeDevice) -> list[str]:
        return [
            node_id
            for frame in device.frames
            for op in frame
            if isinstance(op, dict)
            for node_id in all_ids(op.get("data"))
        ]

    def test_the_index_lists_the_tree_and_the_nav_has_a_link(self) -> None:
        device = self._draw("/skills")
        ids = self._ids(device)
        self.assertIn("skills-page", ids)
        self.assertIn("nav-skills", ids)
        # The branch has no skill of its own, so it is a muted row; the leaf is the link.
        self.assertIn("skill-branch-note-taking", ids)
        self.assertIn("skill-note-taking-fractal", ids)

    def test_a_skill_page_shows_its_body(self) -> None:
        device = self._draw("/skills/note-taking/fractal")
        ids = self._ids(device)
        self.assertIn("skill-page", ids)
        self.assertIn("skill-body", ids)
        self.assertIn("一个测试技能", repr(device.frames))
        self.assertIn("正文第一行", repr(device.frames))

    def test_an_unknown_skill_says_so_instead_of_raising(self) -> None:
        device = self._draw("/skills/note-taking/missing")
        self.assertIn("skill-page", self._ids(device))
        self.assertIn("没有这个技能", repr(device.frames))


if __name__ == "__main__":
    unittest.main()
