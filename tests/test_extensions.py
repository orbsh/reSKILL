"""reSKILL's extension surface over reflux's loader (ADR 0008 §2.7): what an app gets to decide.

The mechanism — `ext.toml`, the whitelist, the import, the rollback — is tested in reflux
(`tests/test_extensions.py` there). What is measured here is this application's half: the built-ins
load in the configured order, a project extension wins over a packaged one, the API mounts on the live
app (`auth=False` really removes the gate), the login seam and the region table are reSKILL's, and the
config an extension reads is manifest → own config → `[extension.<name>]`.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pydantic import BaseModel

from reskill.core.config import ExtensionsConfig, Settings
from reskill.ext import regions
from reskill.ext.loader import BUILTIN_ROOT, extension_infos, load_extensions
from tests.fakes import FakeDevice, run_sync
from tests.harness import fresh_app


def settings_with(**extensions) -> Settings:
    """The deployment's settings, with the extension section replaced by the case's own."""
    return Settings(extensions=ExtensionsConfig(**extensions))


def write(root: str | Path, name: str, entry: str, *, setting: str = "") -> Path:
    directory = Path(root) / name
    directory.mkdir(parents=True)
    (directory / "ext.toml").write_text(
        f'name = "{name}"\nnamespace = "{name}"\napi = 1\n{setting}', encoding="utf-8"
    )
    (directory / "extension.py").write_text(entry, encoding="utf-8")
    return directory


def page_of(app, device: FakeDevice):
    run_sync(app._draw(device))
    for frame in device.frames:
        for op in frame:
            if op.get("action") == "set" and op.get("slot") == "routes":
                return op["data"]
    raise AssertionError("no page drawn")


class Builtins(unittest.TestCase):
    def test_a_product_deployment_loads_its_features(self) -> None:
        from reskill.app import build_app
        from reskill.skills import available_formats

        app = build_app(auth=False)
        names = {item["name"] for item in extension_infos(app) if item["status"] == "loaded"}

        self.assertTrue({"auth", "chat", "cgi", "skills_tree", "settings", "layout"} <= names)
        self.assertIn("cgi", {fmt.name for fmt in available_formats()})
        self.assertIn("composer", app.islands)
        self.assertIsNotNone(app.routes.match("/chat"))

    def test_the_enabled_order_is_the_load_order(self) -> None:
        app = fresh_app()
        infos = load_extensions(app, settings=settings_with(enabled=["settings", "layout"], paths=[]))

        self.assertEqual([info.name for info in infos], ["settings", "layout"])

    def test_a_disabled_extension_is_skipped(self) -> None:
        app = fresh_app()
        infos = load_extensions(
            app, settings=settings_with(enabled=["layout", "chat"], disabled=["chat"], paths=[])
        )

        self.assertEqual([(info.name, info.status) for info in infos], [("layout", "loaded"), ("chat", "skipped")])

    def test_a_required_extension_that_fails_stops_the_build(self) -> None:
        app = fresh_app()
        with self.assertRaises((RuntimeError, ValueError)):
            load_extensions(app, settings=settings_with(enabled=["nope"], required=["nope"], paths=[]))


class TheTree(unittest.TestCase):
    def test_every_dispatch_goes_through_a_declared_point(self) -> None:
        from reskill.app import build_app

        app = build_app(auth=False)
        self.assertEqual(app.hooks.audit(), [])

    def test_a_loaded_extension_that_needs_a_source_without_one_is_a_problem(self) -> None:
        app = fresh_app()
        load_extensions(app, settings=settings_with(enabled=["skill_rbac"], paths=[]))

        problems = app.hooks.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("rbac.source", problems[0])
        self.assertIn("skill_rbac", problems[0])

    def test_with_a_source_the_same_deployment_is_whole(self) -> None:
        app = fresh_app()
        load_extensions(app, settings=settings_with(enabled=["skill_rbac", "rbac_sql"], paths=[]))

        self.assertEqual(app.hooks.check(), [])


class RootResolution(unittest.TestCase):
    def test_a_project_extension_beats_the_packaged_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            write(project, "layout", "def register(api):\n    api.app.declared.add('project-layout')\n")
            app = fresh_app()

            infos = load_extensions(app, settings=settings_with(enabled=["layout"], paths=[tmp]))

            self.assertEqual([info.status for info in infos], ["loaded"], infos[0].error)
            self.assertIn("project-layout", app.declared)
            self.assertEqual(Path(infos[0].path), project / "layout")

    def test_the_builtins_are_the_last_root(self) -> None:
        app = fresh_app()
        infos = load_extensions(app, settings=settings_with(enabled=["layout"], paths=[]))

        self.assertEqual(infos[0].path, str(BUILTIN_ROOT / "layout"))


class TheSurface(unittest.TestCase):
    def test_a_page_is_mounted_on_the_live_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write(
                tmp,
                "pages",
                '''
def register(api):
    @api.page("/from-extension", title="ext")
    def page(ctx, match):
        return None
''',
            )
            app = fresh_app()
            load_extensions(app, settings=settings_with(enabled=["pages"], paths=[tmp]))

            match = app.routes.match("/from-extension")
            self.assertIsNotNone(match)
            self.assertEqual(match.meta.get("title"), "ext")

    def test_auth_false_removes_the_gate_on_pages_and_uplinks(self) -> None:
        entry = '''
def register(api):
    @api.page("/gated", auth=True)
    def page(ctx, match):
        return None

    async def handler(ctx, frame):
        return None

    api.uplink("gated.send", auth=True)(handler)
'''
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "gated", entry)
            for auth in (True, False):
                app = fresh_app()
                load_extensions(
                    app, settings=settings_with(enabled=["gated"], paths=[tmp]), auth=auth
                )
                self.assertEqual(bool(app.routes.match("/gated").meta.get("auth")), auth)
                self.assertEqual(bool(app.dests.gated("gated.send")), auth)

    def test_auth_false_registers_no_login_seam(self) -> None:
        entry = '''
def register(api):
    async def verify(ctx, credentials, mode):
        return (False, "no")

    api.login(verify)
'''
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "login", entry)
            app = fresh_app()
            load_extensions(app, settings=settings_with(enabled=["login"], paths=[tmp]), auth=False)

            self.assertIsNone(app.hook("reflux.login"))

    def test_two_extensions_cannot_both_claim_the_login_seam(self) -> None:
        entry = '''
def register(api):
    async def verify(ctx, credentials, mode):
        return (True, "u", {})

    api.login(verify)
'''
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "one", entry)
            write(tmp, "two", entry)
            app = fresh_app()
            infos = load_extensions(
                app, settings=settings_with(enabled=["one", "two"], paths=[tmp]), auth=True
            )

            self.assertEqual([info.status for info in infos], ["loaded", "failed"])
            self.assertIn("reflux.login", infos[1].error)

    def test_a_region_lands_in_the_layout_table(self) -> None:
        entry = '''
def register(api):
    def sidebar(scope, props):
        return None

    api.region("left", key="sidebar")(sidebar)
'''
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "side", entry)
            app = fresh_app()
            load_extensions(app, settings=settings_with(enabled=["side"], paths=[tmp]))

            claimed = regions.regions(app)
            self.assertEqual([(region.area, region.key) for region in claimed], [("left", "sidebar")])

    def test_an_unknown_region_is_refused(self) -> None:
        entry = '''
def register(api):
    api.region("ceiling")(lambda scope, props: None)
'''
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "side", entry)
            app = fresh_app()
            infos = load_extensions(app, settings=settings_with(enabled=["side"], paths=[tmp]))

            self.assertEqual(infos[0].status, "failed")
            self.assertIn("ceiling", infos[0].error)

    def test_a_failing_extension_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "bad", 'def register(api):\n    raise RuntimeError("nope")\n')
            write(tmp, "pages", "def register(api):\n    api.app.declared.add('survivor')\n")
            app = fresh_app()

            infos = load_extensions(app, settings=settings_with(enabled=["bad", "pages"], paths=[tmp]))

            self.assertEqual([info.status for info in infos], ["failed", "loaded"])
            self.assertIn("survivor", app.declared)


class Config(unittest.TestCase):
    def test_manifest_setting_then_host_section(self) -> None:
        class DemoConfig(BaseModel):
            path: str = "default.json"
            delay: float = 0.1

        entry = '''
from pydantic import BaseModel

class DemoConfig(BaseModel):
    path: str = "default.json"
    delay: float = 0.1

def register(api):
    api.app.declared.add("path=" + api.config(DemoConfig).path + f":delay={api.config(DemoConfig).delay}")
'''
        with tempfile.TemporaryDirectory() as tmp:
            write(
                tmp,
                "demo",
                entry,
                setting='\n[setting]\npath = "manifest.json"\ndelay = 0.5\n',
            )
            app = fresh_app()
            load_extensions(
                app,
                settings=settings_with(enabled=["demo"], paths=[tmp]).model_copy(
                    update={"extension": {"demo": {"path": "main.json"}}}
                ),
            )

            self.assertIn("path=main.json:delay=0.5", app.declared)

    def test_an_extension_can_read_its_own_config_file(self) -> None:
        entry = '''
def register(api):
    api.app.declared.add("delay=" + str(api.raw_config.get("delay")))
'''
        with tempfile.TemporaryDirectory() as tmp:
            directory = write(tmp, "demo", entry)
            (directory / "config.toml").write_text("delay = 2.5\n", encoding="utf-8")
            app = fresh_app()

            load_extensions(app, settings=settings_with(enabled=["demo"], paths=[tmp]))

            self.assertIn("delay=2.5", app.declared)


if __name__ == "__main__":
    unittest.main()
