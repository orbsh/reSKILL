"""The host extension API: contributions are collected, then mounted on an app."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

from pydantic import BaseModel
from reflux.application import create_app

from reskill.core.config import Settings, settings
from reskill.core.ext.manifest import ExtensionManifest
from reskill.ext.api import ReskillAPI
from reskill.ext.contributions import Contributions
from reskill.ext.loader import _find_extension
from tests.fakes import FakeDevice, run_sync


def _page_from_draw(app, device: FakeDevice):
    run_sync(app._draw(device))
    for frame in device.frames:
        for op in frame:
            if op.get("action") == "set" and op.get("slot") == "routes":
                return op["data"]
    raise AssertionError("no page drawn")


class TestHostExtensions(unittest.TestCase):
    def test_the_hello_example_is_a_valid_host_extension(self) -> None:
        directory = Path(__file__).resolve().parents[1] / "examples" / "demo" / "extensions" / "hello"
        contributions = Contributions()
        api = ReskillAPI(
            name="hello",
            namespace="hello",
            directory=directory,
            settings=settings,
            raw_config={},
            contributions=contributions,
        )

        spec = importlib.util.spec_from_file_location("hello_extension", directory / "extension.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.register(api)

        app = create_app()
        contributions.apply(app, auth=False)
        device = FakeDevice(path="/hello", app=app)
        page = _page_from_draw(app, device)

        self.assertEqual(page["type"], "frame")
        self.assertIn("hello-page", str(page))

    def test_the_product_wires_chat_and_auth_through_extensions(self) -> None:
        from reskill.app import build_app
        from reskill.ext.loader import extension_infos
        from reskill.skills import available_formats

        app = build_app(auth=False)
        names = {item["name"] for item in extension_infos() if item["status"] == "loaded"}

        self.assertTrue({"auth", "chat", "cgi", "skills_tree", "settings"} <= names)
        self.assertIn("cgi", {fmt.name for fmt in available_formats()})
        self.assertIn("composer", app.islands)
        self.assertIsNotNone(app.routes.match("/chat"))

    def test_the_settings_page_is_a_packaged_builtin(self) -> None:
        from reskill.app import build_app
        from reskill.ext.loader import extension_infos

        app = build_app(auth=False)
        names = {item["name"] for item in extension_infos() if item["status"] == "loaded"}

        self.assertIn("settings", names)
        self.assertIsNotNone(app.routes.match("/settings"))
        page = _page_from_draw(app, FakeDevice(path="/settings", app=app))
        self.assertEqual(page["type"], "frame")
        self.assertIn("settings-page", str(page))

    def test_settings_shell_seeds_page_options_for_every_page(self) -> None:
        from reskill.app import build_app

        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        _page_from_draw(app, device)
        seeded = [
            op
            for frame in device.frames
            for op in frame
            if op.get("action") == "set" and op.get("slot") == "__CONFIG__"
        ]
        self.assertEqual(len(seeded), 1)
        self.assertEqual(seeded[0]["data"]["source"]["default"], {"sketch": False})


class TestExtensionConfig(unittest.TestCase):
    def test_manifest_setting_defaults_are_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "demo"
            directory.mkdir()
            (directory / "extension.py").write_text("def register(api): pass\n")
            (directory / "ext.toml").write_text(
                'name = "demo"\nnamespace = "demo"\napi = 1\nentry = "extension.py"\n'
                "[setting]\npath = \"manifest.json\"\ndelay = 0.5\n"
            )

            manifest = ExtensionManifest.from_dir(directory)
            self.assertEqual(manifest.setting, {"path": "manifest.json", "delay": 0.5})

    def test_main_config_extension_section_overrides_manifest_setting(self) -> None:
        class DemoConfig(BaseModel):
            path: str = "default.json"
            delay: float = 0.1

        configured = Settings(extension={"demo": {"path": "main.json", "delay": 2.5}})
        api = ReskillAPI(
            name="demo",
            namespace="demo",
            directory=Path.cwd(),
            settings=configured,
            raw_config={"path": "manifest.json", "delay": 0.5},
            contributions=Contributions(),
        )

        config = api.config(DemoConfig)
        self.assertEqual(config.path, "main.json")
        self.assertEqual(config.delay, 2.5)


class TestExtensionResolution(unittest.TestCase):
    def test_project_extension_overrides_the_packaged_builtin(self) -> None:
        from reskill.core.config import settings

        original = settings.extensions.paths
        try:
            with tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                (project / "auth").mkdir()
                (project / "auth" / "ext.toml").write_text("name = \"auth\"\n")
                settings.extensions.paths = [str(project)]
                found = _find_extension("auth")
                self.assertEqual(found, project / "auth")
        finally:
            settings.extensions.paths = original

    def test_duplicate_project_roots_are_an_error(self) -> None:
        from reskill.core.config import settings

        original = settings.extensions.paths
        try:
            with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
                roots = [Path(first), Path(second)]
                for root in roots:
                    (root / "auth").mkdir()
                    (root / "auth" / "ext.toml").write_text("name = \"auth\"\n")
                settings.extensions.paths = [str(root) for root in roots]
                with self.assertRaises(ValueError):
                    _find_extension("auth")
        finally:
            settings.extensions.paths = original


if __name__ == "__main__":
    unittest.main()
