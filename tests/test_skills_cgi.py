"""CGI skill format: only `skill.php`, metadata, and CGI execution."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from reskill.extensions.cgi.format import CGISkillFormat
from reskill.skills import (
    ClassicSkillFormat,
    SkillsProvider,
    detect_format,
    register_skill_format,
    reset_skill_formats,
)


class TestCGISkills(unittest.TestCase):
    def setUp(self) -> None:
        reset_skill_formats()
        register_skill_format(CGISkillFormat())
        register_skill_format(ClassicSkillFormat())

    def tearDown(self) -> None:
        reset_skill_formats()

    def _write_php_skill(self, root: Path) -> None:
        root.mkdir(parents=True)
        (root / "SKILL.md").write_text(
            "---\ndescription: PHP bridge skill\n---\n# PHP Bridge\n\nCalls the project adapter.\n",
            encoding="utf-8",
        )
        (root / "skill.json").write_text(
            json.dumps({"interpreter": [sys.executable]}), encoding="utf-8"
        )
        (root / "skill.php").write_text(
            "import json, os, sys\n"
            "payload = json.load(sys.stdin)\n"
            "print('Content-Type: application/json')\n"
            "print()\n"
            "print(json.dumps({'args': payload['args'],"
            " 'skill': os.environ['RESKILL_SKILL'],"
            " 'project_root': os.environ['RESKILL_PROJECT_ROOT']}))\n",
            encoding="utf-8",
        )

    def test_only_skill_php_is_detected_and_exposes_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bridge"
            self._write_php_skill(root)

            self.assertEqual(detect_format(root).name, "cgi")
            provider = SkillsProvider([str(Path(tmp))])
            spec = provider.get("bridge").spec
            self.assertEqual(spec.format, "cgi")
            self.assertEqual(spec.description, "PHP bridge skill")
            self.assertEqual(spec.scripts, ["skill.php"])
            self.assertEqual(
                provider.load("bridge", "instructions"),
                "# PHP Bridge\n\nCalls the project adapter.",
            )

    def test_other_entrypoint_names_are_not_claimed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "other"
            root.mkdir()
            (root / "index.php").write_text("<?php echo 'no';", encoding="utf-8")
            (root / "skill.cgi").write_text("#!/bin/sh\necho no\n", encoding="utf-8")

            self.assertIsNone(detect_format(root))

    def test_skill_php_receives_json_payload_and_project_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bridge"
            self._write_php_skill(root)
            provider = SkillsProvider([str(Path(tmp))])

            result = provider.execute_sync(
                skill="bridge",
                script="skill.php",
                args=["hello"],
                params={},
                context=None,
            )
            self.assertEqual(result["code"], 0)
            self.assertEqual(
                result["data"],
                {
                    "args": ["hello"],
                    "skill": "bridge",
                    "project_root": str(Path.cwd()),
                },
            )
            self.assertEqual(result["headers"]["content-type"], "application/json")

    def test_php_entrypoint_can_declare_an_interpreter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "php_echo"
            root.mkdir()
            (root / "skill.json").write_text(
                json.dumps({"description": "PHP-shaped entrypoint", "interpreter": [sys.executable]}),
                encoding="utf-8",
            )
            (root / "skill.php").write_text(
                "import json, sys\n"
                "print('Content-Type: application/json')\n"
                "print()\n"
                "print(json.dumps({'args': json.load(sys.stdin)['args']}))\n",
                encoding="utf-8",
            )
            provider = SkillsProvider([str(Path(tmp))])
            spec = provider.get("php_echo").spec
            self.assertEqual(spec.format, "cgi")
            self.assertEqual(spec.description, "PHP-shaped entrypoint")

            result = asyncio.run(
                provider.execute(
                    skill="php_echo",
                    script="skill.php",
                    args=["one"],
                    params={},
                    context=None,
                )
            )
            self.assertEqual(result["data"], {"args": ["one"]})


if __name__ == "__main__":
    unittest.main()
