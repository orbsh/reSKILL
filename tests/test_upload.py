"""The upload extension: upload seam, format/size limits, attachment state and composer seams."""

from __future__ import annotations

import json
import unittest
from importlib import import_module
from types import SimpleNamespace
from typing import Any

from reflux import Request, UploadFile

from reskill import chat
from reskill.ext import chat_ui
from tests.fakes import FakeDevice, run_sync
from tests.harness import fresh_app, register


class FakeS3:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []
        self.signs: list[dict[str, Any]] = []

    def put_object(self, **kwargs: Any) -> None:
        self.puts.append(kwargs)

    def generate_presigned_url(self, method: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        self.signs.append({"method": method, "params": dict(Params), "expires": ExpiresIn})
        return f"https://bucket.example/{Params['Key']}?X-Amz-Signature=fake"


def _dump(node: Any) -> Any:
    from reflux.sdk import dump

    def wire(item: Any) -> Any:
        if hasattr(item, "model_dump"):
            return dump(item)
        if isinstance(item, dict):
            return {key: wire(value) for key, value in item.items()}
        if isinstance(item, (list, tuple)):
            return [wire(value) for value in item]
        return item

    return wire(node)


def _text(value: str) -> Any:
    from reflux.sdk import h

    return h.text(value)


class UploadBase(unittest.TestCase):
    def setUp(self) -> None:
        self.module = import_module("reskill.extensions.upload.extension")
        self._old_make_client = self.module.make_client
        self.client = FakeS3()
        self.module.make_client = lambda config: self.client
        self.app = fresh_app()
        register(self.app, "chat", auth=False)
        register(self.app, "upload", config=self.config(), auth=False)
        self.device = FakeDevice(path="/chat", app=self.app)
        self.device.data["user"] = "alice"
        self.ctx = self.app.context(self.device)
        self.chat = SimpleNamespace(session_id="chan-1")

    def config(self) -> dict[str, Any]:
        return {"bucket": "bucket", "prefix": "uploads/", "public_base_url": "http://cdn.example"}

    def tearDown(self) -> None:
        self.module.make_client = self._old_make_client

    def marker(self, session_id: str = "chan-1") -> str:
        return f"{self.module.ATTACH_PREFIX}{self.module._session_key(session_id)}"

    def record(
        self,
        name: str = "a.png",
        key: str = "uploads/a.png",
        url: str = "http://cdn.example/uploads/a.png",
        kind: str = "image/png",
    ) -> dict[str, Any]:
        return {
            "name": name,
            "size": 3,
            "type": kind,
            "value": {"url": url, "key": key, "type": kind},
        }

    def attach(self, record: Any, session_id: str = "chan-1") -> None:
        run_sync(
            self.app.dests.dispatch(
                self.device,
                {"dest": self.module.UPLINK, "id": self.marker(session_id), "data": {"file": record}},
            )
        )

    def upload(self, request: Request, file: UploadFile) -> Any:
        return run_sync(self.app.hooks.reflux.upload[request, file])


class TestUploadSeam(UploadBase):
    def test_the_seam_mounts_the_framework_upload_route(self) -> None:
        from reflux.protocol import UPLOAD_PATH

        self.assertEqual(self.app.boot(), {"upload": {"url": UPLOAD_PATH}})

    def test_an_image_is_put_to_the_bucket_and_answered_with_its_link(self) -> None:
        request = Request(method="POST", path="/_reflux/upload", user="alice")
        file = UploadFile(name="my photo.png", content_type="image/png", size=6, body=b"PNGDATA")
        answer = self.upload(request, file)
        self.assertEqual(len(self.client.puts), 1)
        put = self.client.puts[0]
        self.assertEqual(put["Bucket"], "bucket")
        self.assertEqual(put["Body"], b"PNGDATA")
        self.assertEqual(put["ContentType"], "image/png")
        key = answer["key"]
        self.assertTrue(key.startswith("uploads/"))
        self.assertTrue(key.endswith("-my_photo.png"))
        self.assertEqual(put["Key"], key)
        self.assertEqual(answer["url"], f"http://cdn.example/{key}")
        self.assertEqual(answer["type"], "image/png")

    def test_pdf_and_office_files_are_accepted_with_extension_content_types(self) -> None:
        request = Request(method="POST", path="/_reflux/upload", user="alice")
        cases = [
            ("report.pdf", "application/pdf"),
            ("sheet.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("memo.doc", "application/msword"),
            ("sheet.csv", "text/csv"),
        ]
        for name, expected in cases:
            # A hostile browser claim (text/html) must not become the stored Content-Type.
            file = UploadFile(name=name, content_type="text/html", size=2, body=b"hi")
            answer = self.upload(request, file)
            self.assertIn("url", answer)
            self.assertTrue(answer["key"].endswith("-" + name))
            self.assertEqual(answer["type"], expected)
            self.assertEqual(self.client.puts[-1]["ContentType"], expected)

    def test_anonymous_forbidden_formats_and_oversize_uploads_are_refused(self) -> None:
        gated = fresh_app()
        register(gated, "upload", config={"bucket": "bucket", "require_user": True}, auth=False)
        request = Request(method="POST", path="/_reflux/upload", user=None)
        file = UploadFile(name="a.png", content_type="image/png", size=1, body=b"x")
        self.assertEqual(run_sync(gated.hooks.reflux.upload[request, file]), (401, "sign-in required"))
        self.assertEqual(self.client.puts, [])

        signed = Request(method="POST", path="/_reflux/upload", user="alice")
        for name in ("script.exe", "page.html", "noext"):
            bad = UploadFile(name=name, content_type="image/png", size=1, body=b"x")
            status, message = self.upload(signed, bad)
            self.assertEqual(status, 400, name)
            self.assertIn("file type not allowed", message)

        app = fresh_app()
        register(app, "upload", config={"bucket": "bucket", "max_bytes": 1}, auth=False)
        big = UploadFile(name="a.png", content_type="image/png", size=2, body=b"xx")
        self.assertEqual(run_sync(app.hooks.reflux.upload[signed, big])[0], 413)

    def test_configured_formats_bound_both_accept_and_refusal(self) -> None:
        app = fresh_app()
        register(
            app,
            "upload",
            config={"bucket": "bucket", "formats": [".PDF", "docx", "pdf"]},
            auth=False,
        )
        request = Request(method="POST", path="/_reflux/upload", user="alice")
        accepted = UploadFile(name="a.pdf", content_type="application/octet-stream", size=1, body=b"x")
        self.assertIn("url", run_sync(app.hooks.reflux.upload[request, accepted]))
        refused = UploadFile(name="a.png", content_type="image/png", size=1, body=b"x")
        self.assertEqual(run_sync(app.hooks.reflux.upload[request, refused])[0], 400)

        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        [fn] = chat_ui.contributions(app, "composer_prefix")
        dumped = json.dumps(_dump(fn(ctx, self.chat)), ensure_ascii=False)
        self.assertIn('"accept": ".pdf,.docx"', dumped)

    def test_invalid_format_config_is_refused(self) -> None:
        for formats in ([], ["a/b"], ["bad ext"], ["  "]):
            with self.assertRaises(ValueError):
                register(fresh_app(), "upload", config={"bucket": "bucket", "formats": formats}, auth=False)

    def test_without_a_public_base_url_the_link_is_a_presigned_get(self) -> None:
        app = fresh_app()
        register(app, "upload", config={"bucket": "bucket", "link_expires": 60}, auth=False)
        request = Request(method="POST", path="/_reflux/upload", user="alice")
        file = UploadFile(name="b.png", content_type="image/png", size=1, body=b"x")
        answer = run_sync(app.hooks.reflux.upload[request, file])
        self.assertEqual(self.client.signs[0]["method"], "get_object")
        self.assertEqual(self.client.signs[0]["expires"], 60)
        self.assertEqual(self.client.signs[0]["params"]["Bucket"], "bucket")
        self.assertEqual(answer["url"], f"https://bucket.example/{answer['key']}?X-Amz-Signature=fake")

    def test_an_anonymous_upload_is_allowed_by_default(self) -> None:
        request = Request(method="POST", path="/_reflux/upload", user=None)
        file = UploadFile(name="a.png", content_type="image/png", size=1, body=b"x")
        answer = self.upload(request, file)
        self.assertIn("url", answer)

    def test_config_requires_a_bucket(self) -> None:
        with self.assertRaises(ValueError):
            register(fresh_app(), "upload", auth=False)


class TestComposerSurfaces(UploadBase):
    def test_the_composer_prefix_contributes_the_attach_button(self) -> None:
        [fn] = chat_ui.contributions(self.app, "composer_prefix")
        dumped = json.dumps(_dump(fn(self.ctx, self.chat)), ensure_ascii=False)
        self.assertIn('"type": "upload"', dumped)
        self.assertIn('"tag": "file"', dumped)
        self.assertIn(".pdf", dumped)
        self.assertIn(".docx", dumped)
        self.assertIn("rx-composer-upload", dumped)
        self.assertIn("rx-icon-attach", dumped)
        self.assertIn(self.marker(), dumped)
        self.assertIn("upload.attach", dumped)

    def test_the_prefix_prefills_a_stored_attachment(self) -> None:
        self.attach(self.record())
        [fn] = chat_ui.contributions(self.app, "composer_prefix")
        dumped = json.dumps(_dump(fn(self.ctx, self.chat)), ensure_ascii=False)
        self.assertIn("a.png", dumped)
        self.assertIn("http://cdn.example/uploads/a.png", dumped)

    def test_images_render_as_markdown_images_and_files_as_links(self) -> None:
        [prompt] = chat_ui.contributions(self.app, "composer_prompt")
        self.attach(self.record())
        self.assertEqual(prompt(self.ctx, self.chat, {}), "![a.png](http://cdn.example/uploads/a.png)")
        self.attach(
            self.record(
                name="report.pdf",
                key="uploads/report.pdf",
                url="http://cdn.example/uploads/report.pdf",
                kind="application/pdf",
            )
        )
        self.assertEqual(prompt(self.ctx, self.chat, {}), "[report.pdf](http://cdn.example/uploads/report.pdf)")
        self.assertIsNone(prompt(self.ctx, self.chat, {}))
        self.assertEqual(self.ctx.data[self.module.STATE_KEY], {})

    def test_multiple_files_join_with_newlines_and_removal_clears(self) -> None:
        record = self.record()
        self.attach(
            [
                record,
                self.record(
                    name="b.pdf",
                    key="uploads/b.pdf",
                    url="http://cdn.example/uploads/b.pdf",
                    kind="application/pdf",
                ),
            ]
        )
        [prompt] = chat_ui.contributions(self.app, "composer_prompt")
        self.assertEqual(
            prompt(self.ctx, self.chat, {}),
            "![a.png](http://cdn.example/uploads/a.png)\n[b.pdf](http://cdn.example/uploads/b.pdf)",
        )
        self.attach(self.record())
        self.attach(None)
        self.assertIsNone(prompt(self.ctx, self.chat, {}))

    def test_attachments_are_keyed_by_conversation(self) -> None:
        self.attach(self.record())
        other = SimpleNamespace(session_id="chan-2")
        [prompt] = chat_ui.contributions(self.app, "composer_prompt")
        self.assertIsNone(prompt(self.ctx, other, {}))
        [fn] = chat_ui.contributions(self.app, "composer_prefix")
        self.assertNotIn("a.png", json.dumps(_dump(fn(self.ctx, other)), ensure_ascii=False))
        self.assertIsNotNone(prompt(self.ctx, self.chat, {}))


class TestComposerHooks(unittest.TestCase):
    def _composer_dump(self, app: Any) -> dict[str, Any]:
        device = FakeDevice(path="/chat", app=app)
        run_sync(app._draw(device))
        ctx = app.context(device)
        return _dump(chat._composer_form(ctx, chat.state(ctx)))

    def test_the_composer_form_places_prefix_nodes_inside_the_loom_content(self) -> None:
        app = fresh_app()
        register(app, "chat", auth=False)
        chat_ui.claim(app, area="composer_prefix", fn=lambda ctx, chat: [_text("PREFIX")])
        dumped = self._composer_dump(app)
        node = _find_class(dumped, "rx-composer-content")
        self.assertIsNotNone(node)
        children = node["children"]
        self.assertEqual(children[0]["slot"]["value"]["default"], "PREFIX")
        self.assertEqual(children[1]["type"], "input")
        self.assertEqual(children[1]["tag"], "text")
        field = _find_class(dumped, "rx-composer-field")
        self.assertEqual(field["type"], "loom")
        self.assertTrue(field["attrs"]["box"])
        layout = _find_class(dumped, "rx-composer-layout")
        self.assertIsNotNone(layout)
        self.assertIn("stack", layout["attrs"]["class"])
        self.assertIs(layout["children"][0], node)
        self.assertIn("stack-actions", json.dumps(layout, ensure_ascii=False))

    def test_without_a_prefix_contribution_the_content_still_holds_the_field(self) -> None:
        app = fresh_app()
        register(app, "chat", auth=False)
        dumped = self._composer_dump(app)
        content = _find_class(dumped, "rx-composer-content")
        self.assertIsNotNone(content)
        self.assertEqual(len(content["children"]), 1)
        self.assertEqual(content["children"][0]["type"], "input")
        self.assertEqual(content["children"][0]["tag"], "text")
        self.assertIsNone(_find_class(dumped, "rx-composer-upload"))

    def test_prompt_contributions_extend_the_text_and_failures_are_skipped(self) -> None:
        app = fresh_app()
        register(app, "chat", auth=False)
        chat_ui.claim(app, area="composer_prompt", fn=lambda ctx, chat, data: f"extra:{data.get('n')}")

        def broken(ctx, chat, data):
            raise RuntimeError("bad contribution")

        chat_ui.claim(app, area="composer_prompt", fn=broken)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        chat_state = SimpleNamespace(session_id="chan-1")
        self.assertEqual(
            chat._prompt_text(ctx, chat_state, {"data": {"text": "hello", "n": 1}}),
            "hello\n\nextra:1",
        )
        self.assertEqual(
            chat._prompt_text(ctx, chat_state, {"data": {"text": "", "n": 2}}),
            "extra:2",
        )
        self.assertEqual(
            chat._prompt_text(ctx, chat_state, {"data": {"text": "plain"}}),
            "plain\n\nextra:None",
        )
        self.assertIsNone(chat._prompt_text(ctx, chat_state, {"data": {}}))

    def test_prompt_contribution_returning_none_keeps_the_text(self) -> None:
        app = fresh_app()
        register(app, "chat", auth=False)
        chat_ui.claim(app, area="composer_prompt", fn=lambda ctx, chat, data: None)
        device = FakeDevice(path="/chat", app=app)
        ctx = app.context(device)
        chat_state = SimpleNamespace(session_id="chan-1")
        self.assertEqual(chat._prompt_text(ctx, chat_state, {"data": {"text": "hi"}}), "hi")

    def test_a_typed_message_and_an_uploaded_file_land_in_one_prompt(self) -> None:
        module = import_module("reskill.extensions.upload.extension")
        old_make_client = module.make_client
        module.make_client = lambda config: FakeS3()
        old_factory = chat.settings.model_factory

        class FakeModel:
            name = "fake"

            async def reply(self, context):
                yield ""

        try:
            chat.settings.model_factory = lambda ctx: FakeModel()
            app = fresh_app()
            register(app, "chat", auth=False)
            register(
                app,
                "upload",
                config={"bucket": "bucket", "public_base_url": "http://cdn.example"},
                auth=False,
            )
            device = FakeDevice(path="/chat", app=app)
            device.data["user"] = "alice"
            device.data["channel_id"] = "chan-1"
            run_sync(app._draw(device))
            ctx = app.context(device)
            state = chat.state(ctx)
            marker = f"{module.ATTACH_PREFIX}{module._session_key(state.session_id)}"
            record = {
                "name": "report.docx",
                "size": 3,
                "type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "value": {
                    "url": "http://cdn.example/uploads/report.docx",
                    "key": "uploads/report.docx",
                    "type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                },
            }
            run_sync(
                app.dests.dispatch(
                    device,
                    {"dest": module.UPLINK, "id": marker, "data": {"file": record}},
                )
            )

            async def scenario() -> None:
                await chat.on_send(ctx, {"data": {"text": "look"}})
                task = state.task
                if task is not None:
                    await task

            run_sync(scenario())
            self.assertEqual(
                state.turns[0].text,
                "look\n\n[report.docx](http://cdn.example/uploads/report.docx)",
            )
            self.assertEqual(ctx.data[module.STATE_KEY], {})
        finally:
            module.make_client = old_make_client
            chat.settings.model_factory = old_factory


def _find_class(node: Any, name: str) -> Any:
    if isinstance(node, dict):
        attrs = node.get("attrs")
        classes = attrs.get("class") if isinstance(attrs, dict) else None
        if isinstance(classes, list) and name in classes:
            return node
        for value in node.values():
            found = _find_class(value, name)
            if found is not None:
                return found
    elif isinstance(node, (list, tuple)):
        for value in node:
            found = _find_class(value, name)
            if found is not None:
                return found
    return None


if __name__ == "__main__":
    unittest.main()
