"""CGI skill format: entrypoint detection, metadata, and CGI execution."""

from __future__ import annotations

import asyncio
import json
import stat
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

    def _write_cgi(self, root: Path) -> None:
        root.mkdir(parents=True)
        (root / "SKILL.md").write_text(
            "---\ndescription: CGI echo skill\n---\n# CGI Echo\n\nReads a JSON payload.\n",
            encoding="utf-8",
        )
        script = root / "skill.cgi"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "payload = json.load(sys.stdin)\n"
            "print('Content-Type: application/json')\n"
            "print()\n"
            "print(json.dumps({'args': payload['args'], 'skill': os.environ['RESKILL_SKILL']}))\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def test_cgi_entrypoint_owns_the_directory_and_exposes_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "echo"
            self._write_cgi(root)

            self.assertEqual(detect_format(root).name, "cgi")
            provider = SkillsProvider([str(Path(tmp))])
            spec = provider.get("echo").spec
            self.assertEqual(spec.format, "cgi")
            self.assertEqual(spec.description, "CGI echo skill")
            self.assertEqual(spec.scripts, ["skill.cgi"])
            self.assertEqual(
                provider.load("echo", "instructions"),
                "# CGI Echo\n\nReads a JSON payload.",
            )

    def test_cgi_receives_json_payload_and_returns_cgi_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "echo"
            self._write_cgi(root)
            provider = SkillsProvider([str(Path(tmp))])

            result = provider.execute_sync(
                skill="echo",
                script="skill.cgi",
                args=["hello"],
                params={},
                context=None,
            )
            self.assertEqual(result["code"], 0)
            self.assertEqual(result["data"], {"args": ["hello"], "skill": "echo"})
            self.assertEqual(result["headers"]["content-type"], "application/json")

    def test_php_entrypoint_can_declare_an_interpreter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "php_echo"
            root.mkdir()
            (root / "skill.json").write_text(
                json.dumps({"description": "PHP-shaped entrypoint", "interpreter": [sys.executable]}),
                encoding="utf-8",
            )
            (root / "index.php").write_text(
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
                    script="index.php",
                    args=["one"],
                    params={},
                    context=None,
                )
            )
            self.assertEqual(result["data"], {"args": ["one"]})

    def test_shell_style_cgi_without_metadata_is_still_loadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "plain"
            root.mkdir()
            script = root / "index.cgi"
            script.write_text("#!/bin/sh\nprintf 'Status: 204 No Content\\n\\n'\n", encoding="utf-8")
            script.chmod(script.stat().st_mode | stat.S_IXUSR)

            provider = SkillsProvider([str(Path(tmp))])
            spec = provider.get("plain").spec
            self.assertEqual(spec.format, "cgi")
            result = provider.execute_sync(
                skill="plain", script=None, args=[], params={}, context=None
            )
            self.assertEqual(result["status"], 204)
            self.assertEqual(result["code"], 0)


if __name__ == "__main__":
    unittest.main()
