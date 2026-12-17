"""The filewatch extension and the generic file.changed point."""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
import unittest
from pathlib import Path

from reskill.extensions.filewatch.extension import ChangeCollector, FileWatchConfig, PollingWatcher
from reskill.extensions.filewatch.matcher import GlobMatcher
from reskill.hooks import FileChange
from tests.harness import fresh_app, register


@contextlib.contextmanager
def _pushd(path: Path):
    previous = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class TestGlobMatcher(unittest.TestCase):
    def test_supports_relative_project_root_globs_and_ancestors(self) -> None:
        matcher = GlobMatcher([
            ".reskill/**",
            "**/__pycache__/**",
            "**/*.pyc",
            "**/.sync.lock",
        ])
        self.assertTrue(matcher.ignored(".reskill/skills_tree.sqlite3"))
        self.assertTrue(matcher.ignored("skills/a/__pycache__/x.pyc"))
        self.assertTrue(matcher.ignored("skills/a/__pycache__"))
        self.assertTrue(matcher.ignored("skills/a/__pycache__/sub/"))
        self.assertTrue(matcher.ignored("skills/a/x.pyc"))
        self.assertTrue(matcher.ignored("skills/a/.sync.lock"))
        self.assertFalse(matcher.ignored("skills/a/skill.py"))
        self.assertFalse(matcher.ignored("skills/a/references/guide.md"))

    def test_case_insensitive_only_on_windows(self) -> None:
        matcher = GlobMatcher(["**/__pycache__/**"])
        self.assertTrue(matcher.ignored("skills/a/__pycache__/x"))
        self.assertFalse(matcher.ignored("skills/a/Other/x"))


class TestCollector(unittest.TestCase):
    def test_debounces_and_normalises_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "skills" / "a").mkdir(parents=True)
            target = base / "skills" / "a" / "skill.py"
            target.write_text("v1", encoding="utf-8")
            app = fresh_app()
            seen: list[tuple[FileChange, ...]] = []

            @app.hooks.file.changed
            async def changed(changes) -> None:
                seen.append(changes)

            async def scenario() -> None:
                collector = ChangeCollector(
                    app=app,
                    matcher=GlobMatcher(["**/__pycache__/**"]),
                    debounce_ms=20,
                )
                collector.attach(asyncio.get_running_loop())
                with _pushd(base):
                    collector.submit(str(target), "modified")
                    collector.submit(str(target), "modified")
                    await asyncio.sleep(0.08)
                collector.close()

            asyncio.run(scenario())
            self.assertEqual(seen, [ (FileChange("skills/a/skill.py", "modified"),) ])

    def test_ignored_paths_are_not_dispatched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "skills" / "a" / "__pycache__" / "x.pyc"
            cache.parent.mkdir(parents=True)
            cache.write_bytes(b"x")
            app = fresh_app()
            seen = []

            @app.hooks.file.changed
            async def changed(changes) -> None:
                seen.append(changes)

            async def scenario() -> None:
                collector = ChangeCollector(
                    app=app,
                    matcher=GlobMatcher(["**/__pycache__/**"]),
                    debounce_ms=10,
                )
                collector.attach(asyncio.get_running_loop())
                with _pushd(base):
                    collector.submit(str(cache), "created")
                    await asyncio.sleep(0.05)
                collector.close()

            asyncio.run(scenario())
            self.assertEqual(seen, [])

    def test_polling_extension_dispatches_a_real_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            skills = base / "skills"
            skills.mkdir()
            app = fresh_app()
            seen: list[tuple[FileChange, ...]] = []

            @app.hooks.file.changed
            async def changed(changes) -> None:
                seen.append(changes)

            register(
                app,
                "filewatch",
                config={
                    "roots": ["skills"],
                    "backend": "polling",
                    "poll_interval_ms": 50,
                    "debounce_ms": 10,
                },
            )

            async def scenario() -> None:
                with _pushd(base):
                    for hook in app._startup:
                        await hook()
                    try:
                        (skills / "new").mkdir()
                        (skills / "new" / "skill.py").write_text("v1", encoding="utf-8")
                        for _ in range(40):
                            if seen:
                                break
                            await asyncio.sleep(0.03)
                    finally:
                        for hook in reversed(app._shutdown):
                            await hook()

            asyncio.run(scenario())
            self.assertTrue(seen)
            self.assertIn(
                "skills/new/skill.py",
                [change.path for batch in seen for change in batch],
            )


if __name__ == "__main__":
    unittest.main()
