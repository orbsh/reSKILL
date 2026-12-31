"""Skill format detection, loading and exporting."""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path

from reskill.core.context import AgentContext
from reskill.skills import (
    ClassicSkillFormat,
    PythonSkillFormat,
    SkillFormatConflictError,
    SkillFormatError,
    SkillsProvider,
    detect_format,
    export_python_skill,
    register_skill_format,
    reset_skill_formats,
)


class SkillFormatCase(unittest.TestCase):
    def setUp(self) -> None:
        reset_skill_formats()
        register_skill_format(PythonSkillFormat())
        register_skill_format(ClassicSkillFormat())

    def tearDown(self) -> None:
        reset_skill_formats()


class TestDetection(SkillFormatCase):
    def test_skill_py_is_python_and_skill_md_is_classic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            python = root / "python_one"
            python.mkdir()
            (python / "skill.py").write_text("class Skill:\n    pass\n")
            classic = root / "classic_one"
            classic.mkdir()
            (classic / "SKILL.md").write_text("# Classic\n")

            self.assertEqual(detect_format(python).name, "python")
            self.assertEqual(detect_format(classic).name, "classic")

    def test_two_formats_for_one_directory_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "skill.py").write_text("class Skill:\n    pass\n")
            (root / "SKILL.md").write_text("# Both\n")

            with self.assertRaises(SkillFormatConflictError):
                detect_format(root)


class TestClassicSkills(SkillFormatCase):
    def test_classic_skill_loads_frontmatter_and_runs_a_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "echo"
            (root / "scripts").mkdir(parents=True)
            (root / "SKILL.md").write_text(
                "---\ndescription: Echo input\n---\n# Echo\n\nUse the script.\n"
            )
            (root / "scripts" / "run.py").write_text(
                "import json, sys\nprint(json.dumps({'args': sys.argv[1:]}))\n"
            )

            provider = SkillsProvider([str(Path(tmp))])
            spec = provider.get("echo").spec
            self.assertEqual(spec.format, "classic")
            self.assertEqual(spec.description, "Echo input")
            self.assertEqual(provider.load("echo", "instructions"), "# Echo\n\nUse the script.")

            result = asyncio.run(
                provider.execute(
                    skill="echo", script="run.py", args=["hello"], params={}, context=None
                )
            )
            self.assertEqual(result["code"], 0)
            self.assertEqual(result["data"], {"args": ["hello"]})


class TestPythonSkills(SkillFormatCase):
    def _write_python_skill(self, root: Path) -> None:
        (root / "skill.py").write_text(
            '''"""Order operations."""

from reskill.skills import Skill, entry, island


class OrderSkill(Skill):
    """Order operations."""

    @entry
    def quote(self, item_id: str) -> dict:
        """Quote an item.

        Args:
            item_id: Public item identifier.

        Returns:
            The quote payload with the requested item.
        """
        return {"item_id": item_id}

    def helper(self) -> str:
        """Not a skill operation."""
        return "helper"

    @island("shipping")
    def shipping(self, scope, props):
        """The shipping form."""
        return None
'''
        )

    def test_python_skill_builds_interface_and_executes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "orders"
            root.mkdir()
            self._write_python_skill(root)

            provider = SkillsProvider([str(Path(tmp))])
            spec = provider.get("orders").spec
            self.assertEqual(spec.format, "python")
            self.assertEqual(spec.scripts, ["quote"])
            self.assertIn("quote", spec.interface["methods"])
            self.assertEqual(spec.metadata["islands"], ["shipping"])
            method = spec.interface["methods"]["quote"]
            self.assertEqual(method["parameters"][0]["description"], "Public item identifier.")
            self.assertEqual(method["returns"]["type"], "dict")
            self.assertEqual(method["returns"]["description"], "The quote payload with the requested item.")

            result = asyncio.run(
                provider.execute(
                    skill="orders", script="quote", args=[], params={"item_id": "42"}, context=None
                )
            )
            self.assertEqual(result, {"data": {"item_id": "42"}, "error": "", "code": 0})

    def test_an_async_method_runs_on_the_loop_that_awaits_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "asynctest"
            root.mkdir()
            (root / "skill.py").write_text(
                '"""Async operations."""\n\n'
                "import asyncio\n"
                "import threading\n\n"
                "from reskill.skills import Skill, entry\n\n\n"
                "class AsyncSkill(Skill):\n"
                '    """Async operations."""\n\n'
                "    @entry\n"
                "    async def run(self) -> dict:\n"
                '        """Answer."""\n'
                "        return {\n"
                '            "thread": threading.get_ident(),\n'
                '            "loop": id(asyncio.get_running_loop()),\n'
                "        }\n"
            )
            provider = SkillsProvider([str(Path(tmp))])

            async def scenario() -> tuple[dict, dict]:
                here = {"thread": threading.get_ident(), "loop": id(asyncio.get_running_loop())}
                result = await provider.execute(
                    skill="asynctest", script="run", args=[], params={}, context=None
                )
                return here, result

            here, result = asyncio.run(scenario())
            self.assertEqual(result["code"], 0)
            # Same thread, same loop: the coroutine was awaited by its caller, not by a worker.
            self.assertEqual(result["data"], here)

    def test_skill_island_sets_the_reflux_marker_too(self) -> None:
        from reskill.skills import island

        @island("product_card")
        def card(scope, props):
            return None

        self.assertEqual(card.__reskill_island__, "product_card")
        self.assertEqual(card.__reflux_island__, "product_card")

        @island
        def bare_card(scope, props):
            return None

        self.assertEqual(getattr(bare_card, "__reskill_island__"), "bare_card")
        self.assertEqual(getattr(bare_card, "__reflux_island__"), "bare_card")

        @island()
        def empty_card(scope, props):
            return None

        self.assertEqual(getattr(empty_card, "__reskill_island__"), "empty_card")

    def test_python_skill_requires_a_marked_class(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "plain"
            root.mkdir()
            (root / "skill.py").write_text(
                'class PlainSkill:\n    """No marker."""\n\n    def run(self) -> str:\n        return "no"\n'
            )
            with self.assertRaises(SkillFormatError):
                PythonSkillFormat().load(root)

    def test_python_skill_registers_its_islands_with_the_host_api(self) -> None:
        class FakeAPI:
            def __init__(self) -> None:
                self.islands: list[tuple[str, object]] = []

            def island(self, name=None):
                def add(fn):
                    self.islands.append((name or fn.__name__, fn))
                    return fn

                return add

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "orders"
            root.mkdir()
            self._write_python_skill(root)
            api = FakeAPI()
            PythonSkillFormat().load(root, api=api)

            self.assertEqual([name for name, _ in api.islands], ["shipping"])

    def test_python_skill_tool_returns_plain_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cards"
            root.mkdir()
            (root / "skill.py").write_text(
                '''"""Card skill."""


from reskill.skills import Skill, entry


class CardSkill(Skill):
    """Card skill."""

    @entry
    def cards(self) -> dict:
        """Return a card."""
        return {"count": 1}

    @entry
    def only_ui(self) -> None:
        """Return nothing; the UI was sent separately."""
        return None
'''
            )
            provider = SkillsProvider([str(Path(tmp))])
            tool = next(spec for spec in provider.tool_specs() if spec.name == "run_skill_script")
            payload = json.loads(tool.handler({"skill_name": "cards", "script_path": "cards"}))
            self.assertEqual(payload["data"], {"count": 1})
            self.assertNotIn("views", payload)
            empty = tool.handler({"skill_name": "cards", "script_path": "only_ui"})
            self.assertEqual(empty, "")

    def test_python_skill_can_ask_the_turn_runtime(self) -> None:
        from reskill.core.context import AgentContext

        class Runtime:
            def ask(self, fields, **kwargs):
                return {"name": "Alice"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ask"
            root.mkdir()
            (root / "skill.py").write_text(
                '''"""Ask skill."""
from reskill.skills import Skill, ask, entry


class AskSkill(Skill):
    """Ask skill."""

    @entry
    def need_name(self) -> dict:
        """Ask for a name."""
        return {"answer": ask(["name"])}
'''
            )
            provider = SkillsProvider([str(Path(tmp))])
            result = asyncio.run(
                provider.execute(
                    skill="ask",
                    script="need_name",
                    args=[],
                    params={},
                    context=AgentContext(metadata={"skill_runtime": Runtime()}),
                )
            )
            self.assertEqual(result["data"], {"answer": {"name": "Alice"}})

    def test_python_skill_can_emit_ui_through_ctx(self) -> None:
        from reskill.core.context import AgentContext

        class Runtime:
            def __init__(self) -> None:
                self.sent: list[tuple] = []

            def send_ui(self, view, **kwargs):
                self.sent.append((view, kwargs))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ui"
            root.mkdir()
            (root / "skill.py").write_text(
                '''"""UI skill."""


from reskill.skills import Skill, entry


class UISkill(Skill):
    """UI skill."""

    @entry
    def greet(self, name: str = "world") -> dict:
        """Send a greeting and return the name."""
        self.ctx.send_ui({"type": "text", "slot": {"value": {"default": f"hi {name}"}}})
        return {"name": name}
'''
            )
            provider = SkillsProvider([str(Path(tmp))])
            runtime = Runtime()
            result = asyncio.run(
                provider.execute(
                    skill="ui",
                    script="greet",
                    args=[],
                    params={"name": "Alice"},
                    context=AgentContext(metadata={"skill_runtime": runtime}),
                )
            )
            self.assertEqual(result["data"], {"name": "Alice"})
            self.assertEqual(len(runtime.sent), 1)
            parameters = provider.get("ui").spec.interface["methods"]["greet"]["parameters"]
            self.assertEqual([parameter["name"] for parameter in parameters], ["name"])

    def test_python_skill_exports_to_classic_skill_md(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "orders"
            root.mkdir()
            self._write_python_skill(root)
            target = export_python_skill(root, output=Path(tmp) / "orders-classic")

            text = (target / "SKILL.md").read_text()
            self.assertIn("name: orders", text)
            self.assertIn("description: Order operations.", text)
            self.assertIn("### `quote`", text)
            self.assertIn("## Islands", text)
            self.assertIn("`shipping`", text)


class TestClassicSkillEnvironment(unittest.TestCase):
    def test_turn_metadata_becomes_the_context_env(self) -> None:
        """`CONTEXT_METADATA_<KEY>` is derived from the metadata key, not typed twice.

        Eighteen classic skills read `CONTEXT_METADATA_ACCESS_TOKEN`; the name only means something
        because `_flatten_context` walks the same mapping a Python skill reads as `ctx.access_token`.
        """
        from reskill.skills.classic import _flatten_context

        context = AgentContext(
            user_id="102781",
            session_id="reskill:102781",
            metadata={"access_token": "tok-1"},
        )
        env = _flatten_context(context)
        self.assertEqual(env["CONTEXT_METADATA_ACCESS_TOKEN"], "tok-1")
        self.assertEqual(env["CONTEXT_USER_ID"], "102781")
        self.assertIn('"access_token": "tok-1"', env["CONTEXT_JSON"])


if __name__ == "__main__":
    unittest.main()
