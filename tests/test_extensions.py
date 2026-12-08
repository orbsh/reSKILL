"""The host extension API: contributions are collected, then mounted on an app."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from reflux.application import create_app

from reskill.core.config import settings
from reskill.ext.api import ReskillAPI
from reskill.ext.contributions import Contributions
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
        directory = Path(__file__).resolve().parents[1] / "examples" / "hello"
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

        app = build_app(auth=False)
        names = {item["name"] for item in extension_infos() if item["status"] == "loaded"}

        self.assertTrue({"auth", "chat", "skills"} <= names)
        self.assertIn("composer", app.islands)
        self.assertIsNotNone(app.routes.match("/chat"))


if __name__ == "__main__":
    unittest.main()
