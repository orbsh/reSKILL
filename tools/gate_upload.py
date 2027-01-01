#!/usr/bin/env python3
"""Upload gate — the composer's attach button, upload, links and limits in a real browser.

Proves what the unit tests cannot: the attach button sits inside the composer field box left of
the textarea, its file input accepts the configured formats, picking a file posts its bytes
through the extension's `reflux.upload` seam into the S3 fake, the chip appears inside the box,
sending appends a Markdown image (images) or link (pdf/office) to the user's message, the
composer reset clears the chip, and removing an attached file drops its link.

    python3 tools/gate_upload.py

Exit code 0 = gate passed.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from reflux.testing.cdp import console_errors, open_page, report  # noqa: E402

from reskill import chat  # noqa: E402
from reskill.app import build_app  # noqa: E402
from reskill.core.config import settings as core_settings  # noqa: E402
from reskill.extensions.channel.store import SQLiteChannelStore  # noqa: E402


class FakeS3:
    def __init__(self) -> None:
        self.puts: list[dict] = []

    def put_object(self, **kwargs) -> None:
        self.puts.append(kwargs)

    def generate_presigned_url(self, method: str, Params: dict, ExpiresIn: int) -> str:
        return f"https://bucket.example/{Params['Key']}"


class FakeModel:
    name = "fake-gate"

    async def reply(self, context):
        yield "收到"


def wait_for(predicate, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def pick_file(cdp, path: Path) -> None:
    cdp.call("DOM.enable")
    root = cdp.call("DOM.getDocument", depth=1)["root"]["nodeId"]
    node = cdp.call(
        "DOM.querySelector", nodeId=root, selector="#composer-row .rx-composer-upload input[type=file]"
    )
    if not node.get("nodeId"):
        raise RuntimeError("no composer upload input on the page")
    cdp.call("DOM.setFileInputFiles", files=[str(path)], nodeId=node["nodeId"])


def type_and_send(cdp, text: str) -> None:
    cdp.eval(
        "(() => { const t = document.querySelector('#composer-row textarea');"
        f" t.value = {text!r}; t.dispatchEvent(new Event('input', {{bubbles: true}}));"
        " t.blur(); return t.value; })()"
    )
    cdp.click_js(
        "[...document.querySelectorAll('#composer-row button')].find(b => b.textContent.trim() === '发送')"
    )


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    tmp = Path(tempfile.mkdtemp(prefix="reskill-upload-gate-"))
    try:
        first = tmp / "pic.png"
        first.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
        document = tmp / "report.pdf"
        document.write_bytes(b"%PDF-1.4 report")
        second = tmp / "second.png"
        second.write_bytes(b"\x89PNG\r\n\x1a\nsecond")
        fake = FakeS3()
        boto_module = types.ModuleType("boto3")
        boto_module.client = lambda service, **kwargs: fake  # type: ignore[attr-defined]
        old_boto = sys.modules.get("boto3")
        sys.modules["boto3"] = boto_module
        try:
            with tempfile.TemporaryDirectory() as where:
                os.chdir(where)
                try:
                    core_settings.auth.mode = "dev"
                    settings = core_settings.model_copy(deep=True)
                    settings.extensions.enabled = [
                        "auth",
                        "chat",
                        "channel",
                        "layout",
                        "skills_tree",
                        "settings",
                        "upload",
                    ]
                    settings.extension = dict(settings.extension or {})
                    settings.extension["auth"] = {"mode": "dev"}
                    settings.extension["upload"] = {
                        "bucket": "bucket",
                        "prefix": "uploads/",
                        "public_base_url": "http://cdn.example",
                        "max_bytes": 1024 * 1024,
                        "formats": ["png", "pdf", "docx"],
                    }
                    chat.settings.model_factory = lambda ctx: FakeModel()
                    app = build_app(settings=settings)
                    seeded = SQLiteChannelStore(".reskill/channels.sqlite3", 40)
                    channel = seeded.create("local-user")
                    seeded.append(channel.id, "local-user", "user", "hi")
                    seeded.close()

                    with open_page(app=app, path="/chat", settle=1.0) as (cdp, _base):
                        drawn = wait_for(lambda: bool(cdp.eval("!!document.querySelector('textarea')")))
                        checks.append(("the chat page drew its composer", bool(drawn), ""))

                        layout = cdp.eval(
                            """(() => {
                              const field = document.querySelector('#composer-row .rx-composer-field');
                              const content = field && field.querySelector('.rx-composer-content');
                              const button = field && field.querySelector('.rx-composer-upload .upload-choose');
                              const input = field && field.querySelector('.rx-composer-upload input[type=file]');
                              const area = field && field.querySelector('textarea');
                              const send = field && [...field.querySelectorAll('button')].find(b => b.textContent.trim() === '发送');
                              if (!field || !content || !button || !input || !area || !send) return null;
                              const r = (el) => { const b = el.getBoundingClientRect(); return {l:b.left,t:b.top,r:b.right,b:b.bottom,w:b.width,h:b.height}; };
                              return {field:r(field), content:r(content), button:r(button), area:r(area), send:r(send),
                                      inContent: content.contains(button),
                                      accept: input.getAttribute('accept') || '',
                                      attachIcon: !!field.querySelector('.rx-composer-upload .rx-icon-attach')};
                            })()"""
                        ) or {}
                        field = layout.get("field") or {}
                        button = layout.get("button") or {}
                        area = layout.get("area") or {}
                        send = layout.get("send") or {}
                        accept = str(layout.get("accept") or "")
                        checks.append(
                            (
                                "the attach button is inside the field box content row",
                                bool(layout.get("inContent"))
                                and bool(layout.get("attachIcon"))
                                and button.get("l", 0) >= field.get("l", 0)
                                and button.get("r", 0) <= area.get("l", 0) + 1
                                and button.get("b", 0) <= field.get("b", 0) + 1,
                                str(layout),
                            )
                        )
                        checks.append(
                            (
                                "the button is compact and left of the textarea",
                                bool(button.get("w", 999) <= 36 and button.get("h", 999) <= 36)
                                and bool(area.get("w", 0) > 200 and send.get("l", 0) >= area.get("r", 0) - 1),
                                f"button={button} area={area} send={send}",
                            )
                        )
                        narrow = cdp.eval(
                            "(() => { const row = document.querySelector('#composer-row');"
                            " const b = row && row.querySelector('.rx-composer-upload .upload-choose');"
                            " const t = row && row.querySelector('textarea');"
                            " if (!row || !b || !t) return null;"
                            " row.style.width = '300px'; row.style.maxWidth = '300px';"
                            " const br = b.getBoundingClientRect(), tr = t.getBoundingClientRect();"
                            " const above = br.bottom <= tr.top + 1;"
                            " row.style.width = ''; row.style.maxWidth = '';"
                            " return {above}; })()"
                        ) or {}
                        checks.append(
                            (
                                "the upload button moves above the textarea when the stack narrows",
                                narrow.get("above") is True,
                                str(narrow),
                            )
                        )
                        cdp.eval(
                            "(() => { const t = document.querySelector('#composer-row textarea');"
                            " t.value = '很长的输入内容'.repeat(24);"
                            " t.dispatchEvent(new Event('input', {bubbles: true})); })()"
                        )
                        time.sleep(0.2)
                        wrapped = cdp.eval(
                            "(() => { const row = document.querySelector('#composer-row');"
                            " const b = row && row.querySelector('.rx-composer-upload .upload-choose');"
                            " const t = row && row.querySelector('textarea');"
                            " const l = row && row.querySelector('.rx-composer-layout');"
                            " if (!row || !b || !t || !l) return null;"
                            " const br = b.getBoundingClientRect(), tr = t.getBoundingClientRect();"
                            " const out = {above: br.bottom <= tr.top + 1,"
                            " multi: t.getAttribute('data-multiline'),"
                            " dir: getComputedStyle(l).flexDirection};"
                            " t.value = ''; t.dispatchEvent(new Event('input', {bubbles: true}));"
                            " return out; })()"
                        ) or {}
                        checks.append(
                            (
                                "a wrapped multiline stack also moves the upload area above the field",
                                wrapped.get("above") is True
                                and wrapped.get("multi") == "true"
                                and wrapped.get("dir") == "column",
                                str(wrapped),
                            )
                        )
                        checks.append(
                            (
                                "the input accepts the configured formats",
                                ".png" in accept and ".pdf" in accept and ".docx" in accept and "image/*" not in accept,
                                repr(accept),
                            )
                        )

                        pick_file(cdp, first)
                        uploaded = wait_for(lambda: len(fake.puts) == 1)
                        put = fake.puts[0] if fake.puts else {}
                        checks.append(
                            (
                                "picking an image posts its bytes to the S3 seam",
                                bool(
                                    uploaded
                                    and put.get("Bucket") == "bucket"
                                    and put.get("Body") == first.read_bytes()
                                    and put.get("ContentType") == "image/png"
                                ),
                                f"puts={len(fake.puts)} bucket={put.get('Bucket')!r}",
                            )
                        )
                        chipped = wait_for(
                            lambda: "pic.png"
                            in str(cdp.eval("document.querySelector('#composer-row .rx-composer-upload .upload-file')?.innerText || ''"))
                        )
                        chip_inside = cdp.eval(
                            "(() => { const f = document.querySelector('#composer-row .rx-composer-field');"
                            " const c = f && f.querySelector('.upload-file');"
                            " if (!f || !c) return false; const a = f.getBoundingClientRect(), b = c.getBoundingClientRect();"
                            " return b.left >= a.left - 1 && b.right <= a.right + 1 && b.top >= a.top - 1 && b.bottom <= a.bottom + 1; })()"
                        )
                        checks.append(
                            ("the uploaded file chip shows inside the box", bool(chipped and chip_inside), f"chipped={chipped} inside={chip_inside}")
                        )

                        type_and_send(cdp, "看看这张图")
                        sent = wait_for(
                            lambda: bool(
                                cdp.eval(
                                    "!![...document.querySelectorAll('#messages > [data-role=\"user\"] img')]"
                                    ".find(i => i.getAttribute('src') && i.getAttribute('src').startsWith('http://cdn.example/uploads/'))"
                                )
                            )
                        )
                        images = cdp.eval(
                            "[...document.querySelectorAll('#messages > [data-role=\"user\"] img')].map(i => i.getAttribute('src'))"
                        ) or []
                        rows = cdp.eval(
                            "[...document.querySelectorAll('#messages > [data-role=\"user\"]')].map(e => e.innerText)"
                        ) or []
                        checks.append(
                            (
                                "the sent user message renders the uploaded image link",
                                bool(
                                    sent
                                    and any(src.startswith("http://cdn.example/uploads/") and src.endswith("-pic.png") for src in images)
                                    and any("看看这张图" in row for row in rows)
                                ),
                                f"images={images} rows={rows}",
                            )
                        )
                        cleared = wait_for(
                            lambda: int(cdp.eval("document.querySelectorAll('#composer-row .rx-composer-upload .upload-file').length") or 0) == 0
                        )
                        checks.append(("sending clears the uploaded chip", bool(cleared), ""))

                        pick_file(cdp, document)
                        pdf_uploaded = wait_for(lambda: len(fake.puts) == 2)
                        put = fake.puts[-1] if fake.puts else {}
                        checks.append(
                            (
                                "a pdf is accepted and stored with its extension content type",
                                bool(
                                    pdf_uploaded
                                    and put.get("Body") == document.read_bytes()
                                    and put.get("ContentType") == "application/pdf"
                                    and str(put.get("Key", "")).endswith("-report.pdf")
                                ),
                                f"puts={len(fake.puts)} key={put.get('Key')!r} type={put.get('ContentType')!r}",
                            )
                        )
                        wait_for(
                            lambda: "report.pdf"
                            in str(cdp.eval("document.querySelector('#composer-row .rx-composer-upload .upload-file')?.innerText || ''"))
                        )
                        type_and_send(cdp, "看看文件")
                        linked = wait_for(
                            lambda: bool(
                                cdp.eval(
                                    "!![...document.querySelectorAll('#messages > [data-role=\"user\"] a')]"
                                    ".find(a => (a.getAttribute('href') || '').startsWith('http://cdn.example/uploads/')"
                                    " && (a.getAttribute('href') || '').endsWith('-report.pdf'))"
                                )
                            )
                        )
                        hrefs = cdp.eval(
                            "[...document.querySelectorAll('#messages > [data-role=\"user\"] a')].map(a => a.getAttribute('href'))"
                        ) or []
                        checks.append(
                            (
                                "the sent pdf message renders as a link",
                                bool(linked and any(h.endswith("-report.pdf") for h in hrefs)),
                                f"hrefs={hrefs}",
                            )
                        )

                        pick_file(cdp, second)
                        wait_for(
                            lambda: "second.png"
                            in str(cdp.eval("document.querySelector('#composer-row .rx-composer-upload .upload-file')?.innerText || ''"))
                        )
                        cdp.click_js("document.querySelector('#composer-row .rx-composer-upload .upload-remove')")
                        removed = wait_for(
                            lambda: int(cdp.eval("document.querySelectorAll('#composer-row .rx-composer-upload .upload-file').length") or 0) == 0
                        )
                        type_and_send(cdp, "第二句")
                        sent2 = wait_for(
                            lambda: "第二句"
                            in str(cdp.eval("[...document.querySelectorAll('#messages > [data-role=\"user\"]')].map(e => e.innerText).join('\\n') || ''"))
                        )
                        rows = cdp.eval(
                            "[...document.querySelectorAll('#messages > [data-role=\"user\"]')].map(e => e.innerText)"
                        ) or []
                        checks.append(
                            (
                                "a removed attachment contributes no link",
                                bool(removed and sent2 and any(row == "第二句" for row in rows)),
                                str(rows),
                            )
                        )
                        noise = "viewBox: Unexpected end of attribute"
                        # The fake CDN host cannot resolve; the failed image GET is this gate's own URL.
                        errors = [
                            error
                            for error in console_errors(cdp)
                            if noise not in error and "ERR_NAME_NOT_RESOLVED" not in error
                        ]
                        checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
                    stored = SQLiteChannelStore(".reskill/channels.sqlite3", 40)
                    rows = stored.messages(channel.id, "local-user", 20)
                    stored.close()
                    user_texts = [row.content for row in rows if row.role == "user"]
                    checks.append(
                        (
                            "the stored user messages carry the image markdown and the pdf link",
                            any(
                                text.startswith("看看这张图\n\n![pic.png](http://cdn.example/uploads/")
                                and text.endswith("-pic.png)")
                                for text in user_texts
                            )
                            and any(
                                text.startswith("看看文件\n\n[report.pdf](http://cdn.example/uploads/")
                                and text.endswith("-report.pdf)")
                                for text in user_texts
                            )
                            and "第二句" in user_texts,
                            str(user_texts),
                        )
                    )
                finally:
                    os.chdir(home)
        finally:
            if old_boto is None:
                sys.modules.pop("boto3", None)
            else:
                sys.modules["boto3"] = old_boto
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return report(checks, gate="RESKILL UPLOAD GATE")


if __name__ == "__main__":
    sys.exit(main())
