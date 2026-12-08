"""Tests for the reusable helpers under reskill.utils."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import typer

from reskill.utils import BaseComponent, ExitCode, StatusComponent
from reskill.utils.config import build_settings_class, get_skill_root, load_settings
from reskill.utils.errors import raise_exit


class TestComponents(unittest.TestCase):
    def test_component_tree_renders_markdown_and_degrades_at_depth(self) -> None:
        tree = BaseComponent(
            title="root",
            content=[
                BaseComponent(
                    title="section",
                    content=[BaseComponent(title="leaf", content="value")],
                )
            ],
        )
        rendered = tree.render(max_md_depth=2)
        self.assertIn("# root", rendered)
        self.assertIn("## section", rendered)
        self.assertIn("```yaml", rendered)

    def test_status_component_includes_status(self) -> None:
        rendered = StatusComponent(title="sync", status="success", progress=100).render()
        self.assertIn("sync", rendered)
        self.assertIn("✅", rendered)
        self.assertIn("[100%]", rendered)


class TestConfig(unittest.TestCase):
    def test_build_and_load_settings_from_skill_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "assets" / "config.yaml").write_text(
                "context:\n  user_id: alice\n", encoding="utf-8"
            )
            cls = build_settings_class(
                name="TestSettings",
                skill_root=root,
                extra_context_fields={"user_id": "CONTEXT_USER_ID"},
            )
            cfg = load_settings(cls, skill_root=root)
            self.assertEqual(cfg.context.user_id, "alice")

    def test_explicit_config_path_is_used(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "custom.yaml"
            config.write_text("context:\n  user_id: bob\n", encoding="utf-8")
            cls = build_settings_class(
                name="PathSettings",
                config_path=config,
                extra_context_fields={"user_id": "CONTEXT_USER_ID"},
            )
            cfg = load_settings(cls, skill_root=Path(tmp))
            self.assertEqual(cfg.context.user_id, "bob")

    def test_get_skill_root_explicit_path(self) -> None:
        self.assertEqual(get_skill_root("/tmp/example"), Path("/tmp/example").resolve())


class TestErrors(unittest.TestCase):
    def test_exit_code_is_raised_for_typer(self) -> None:
        with self.assertRaises(typer.Exit) as raised:
            raise_exit(ExitCode.CONFIG_ERROR, "missing setting")
        self.assertEqual(raised.exception.exit_code, int(ExitCode.CONFIG_ERROR))
