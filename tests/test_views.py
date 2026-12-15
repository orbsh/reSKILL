"""Declarative form views for classic/CGI skills, and the base URL handed to subprocesses."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from reflux.sdk import dump

from reskill.app import build_app
from reskill.core.context import AgentContext
from reskill.skills import ClassicSkillFormat, SkillsProvider, register_skill_format, reset_skill_formats
from reskill.view_adapter import validate_view
from tests.fakes import FakeDevice

VIEW = {
    "view": {
        "kind": "form",
        "id": "shipping",
        "title": "寄件信息",
        "fields": [
            {"name": "receiver", "label": "收件人"},
            {"name": "urgent", "label": "加急", "kind": "bool"},
        ],
        "submit": {"argv": ["save-shipping"]},
    }
}


class TestValidation(unittest.TestCase):
    def test_a_form_view_is_normalised(self) -> None:
        view = validate_view(VIEW["view"])
        self.assertEqual(view.id, "shipping")
        self.assertEqual(view.title, "寄件信息")
        self.assertEqual([field["name"] for field in view.fields], ["receiver", "urgent"])
        self.assertEqual(view.fields[1]["kind"], "bool")
        self.assertEqual(view.argv, ["save-shipping"])

    def test_arbitrary_surfaces_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            validate_view({**VIEW["view"], "sink": "http://evil"})
        with self.assertRaises(ValueError):
            validate_view({**VIEW["view"], "kind": "html"})
        with self.assertRaises(ValueError):
            validate_view({**VIEW["view"], "fields": [{"name": "x", "kind": "textarea"}]})
        with self.assertRaises(ValueError):
            validate_view({**VIEW["view"], "submit": {"argv": ["go"], "url": "http://evil"}})
        with self.assertRaises(ValueError):
            validate_view({**VIEW["view"], "fields": []})


class TestRenderedView(unittest.TestCase):
    def test_render_appends_the_form_and_submit_runs_the_skill_again(self) -> None:
        from reskill.skill_runtime import ChatSkillRuntime
        from reskill.view_adapter import render_view

        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.1.views"))
        runtime.turn_id = "turn-1"
        calls: list[dict] = []

        async def execute(values: dict) -> dict:
            calls.append(values)
            return {"error": ""}

        node = render_view(runtime, VIEW["view"], skill="ship", execute=execute)
        text = json.dumps(dump(node) if hasattr(node, "model_dump") else node, ensure_ascii=False)
        self.assertIn("寄件信息", text)
        self.assertIn("收件人", text)
        self.assertIn("加急", text)
        sink = next((fn for fn, _auth in device.landings.values()), None)
        self.assertIsNotNone(sink, "the form's loom sink was not named as a landing")

        asyncio.run(sink({"receiver": "Alice", "urgent": True}))
        self.assertEqual(calls, [{"receiver": "Alice", "urgent": True}])


class TestProviderBridge(unittest.TestCase):
    def setUp(self) -> None:
        reset_skill_formats()
        register_skill_format(ClassicSkillFormat())
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        skill = root / "shipper"
        (skill / "scripts").mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\ndescription: Ship things\n---\n# Shipper\n")
        (skill / "scripts" / "run.py").write_text(
            "import json, os, sys\n"
            "if 'save-shipping' in sys.argv:\n"
            "    print(json.dumps({'saved': sys.argv[1:], 'receiver': os.environ.get('CONTEXT_METADATA_RECEIVER', '')}))\n"
            "elif 'base' in sys.argv:\n"
            "    print(json.dumps({'base': os.environ.get('RESKILL_BASE_URL'), 'ingress': os.environ.get('RESKILL_INGRESS_URL')}))\n"
            "else:\n"
            "    print(json.dumps({'view': {'kind': 'form', 'id': 'shipping', 'title': '寄件信息',"
            " 'fields': [{'name': 'receiver', 'label': '收件人'}], 'submit': {'argv': ['save-shipping']}}}))\n"
        )
        self.provider = SkillsProvider([str(root)])
        self.app = build_app(auth=False)
        self.device = FakeDevice(path="/chat", app=self.app)
        self.ctx = self.app.context(self.device)
        from reskill.skill_runtime import ChatSkillRuntime

        self.runtime = ChatSkillRuntime(self.ctx, self.ctx.slot("reply.1.views"))
        self.runtime.turn_id = "t1"

    def tearDown(self) -> None:
        reset_skill_formats()
        self.tmp.cleanup()

    def _agent(self) -> SimpleNamespace:
        return SimpleNamespace(
            context=AgentContext(
                user_id="u1",
                session_id="s1",
                metadata={"skill_runtime": self.runtime, "base_url": "http://reskill.test:8000"},
            )
        )

    def test_a_classic_skill_view_is_rendered_and_stripped_from_the_tool_result(self) -> None:
        result = self.provider._tool_run_script(
            {"skill_name": "shipper", "script_path": "run.py", "args": ["form"]},
            agent=self._agent(),
        )
        self.assertEqual(result, "", "the view is UI only; nothing is sent to the LLM")
        frames = repr(self.device.frames)
        self.assertIn("寄件信息", frames)
        sink = next((fn for fn, _auth in self.device.landings.values()), None)
        self.assertIsNotNone(sink)
        asyncio.run(sink({"receiver": "Alice"}))
        self.assertIn("已提交", repr(self.device.frames))

    def test_subprocess_gets_base_url_and_ingress_url(self) -> None:
        result = self.provider._tool_run_script(
            {"skill_name": "shipper", "script_path": "run.py", "args": ["base"]},
            agent=self._agent(),
        )
        payload = json.loads(result)
        self.assertEqual(payload["data"]["base"], "http://reskill.test:8000")
        self.assertEqual(payload["data"]["ingress"], "http://reskill.test:8000/internal/views")


if __name__ == "__main__":
    unittest.main()
