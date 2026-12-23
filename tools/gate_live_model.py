#!/usr/bin/env python3
"""Live-model gate — the real engine against a fake OpenAI server, through the real page.

Every other chat test injects a fake model, so `ReskillModel.reply` and the engine's streaming loop
were never exercised together. This gate starts a fake `/v1/chat/completions` (SSE), points the core
settings at it, and drives the page: the composer, the streamed answer, the status line, no console
errors. It also pins the shape that broke once: `LLMAgent.arun` is a coroutine returning the event
generator, so `reply` must await it before iterating.

    python3 tools/gate_live_model.py

Exit code 0 = gate passed.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from aiohttp import web

REPO = Path(__file__).resolve().parent.parent
READY = threading.Event()
BASE: dict[str, str] = {}


async def completions(request: web.Request) -> web.StreamResponse:
    """One streamed answer, in the shape the OpenAI SDK parses."""
    await request.json()
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await response.prepare(request)

    def chunk(delta: dict, finish: str | None = None) -> bytes:
        payload = {
            "id": "chatcmpl-gate",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": "fake",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode()

    for piece in ("你好", "，我是假模型"):
        await response.write(chunk({"content": piece}))
        await asyncio.sleep(0.03)
    await response.write(chunk({}, "stop"))
    await response.write(b"data: [DONE]\n\n")
    return response


def serve_llm() -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", completions)
    runner = web.AppRunner(app)
    loop.run_until_complete(runner.setup())
    site = web.TCPSite(runner, "127.0.0.1", 0)
    loop.run_until_complete(site.start())
    sockets = site._server.sockets  # type: ignore[union-attr]
    BASE["url"] = f"http://127.0.0.1:{sockets[0].getsockname()[1]}/v1"
    READY.set()
    loop.run_forever()


def wait_for(predicate, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def main() -> int:
    threading.Thread(target=serve_llm, daemon=True).start()
    if not READY.wait(5):
        print("RESKILL LIVE MODEL GATE: the fake LLM server did not start")
        return 1

    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            # The core reads its settings when it is imported, so the environment comes first.
            shutil.copy(REPO / "config.toml", Path(where) / "config.toml")
            os.environ["SKILLFORGE__LLM__MODEL"] = "openai:gate"
            os.environ["SKILLFORGE__LLM__API_KEY"] = "gate"
            os.environ["SKILLFORGE__LLM__BASE_URL"] = BASE["url"]

            sys.path.insert(0, str(REPO / "src"))
            sys.path.insert(0, str(REPO))

            from reflux.testing.cdp import console_errors, open_page, report  # noqa: PLC0415

            from reskill.app import build_app  # noqa: PLC0415

            app = build_app(auth=False)
            with open_page(app=app, path="/chat", settle=0.9) as (cdp, _base):
                drawn = wait_for(lambda: bool(cdp.eval("!!document.querySelector('textarea')")))
                checks.append(("the composer is on the page", bool(drawn), ""))

                cdp.eval(
                    "(() => {"
                    " const input = document.querySelector('textarea');"
                    " input.value = 'hi';"
                    " input.dispatchEvent(new Event('input', {bubbles: true}));"
                    " return input.value;"
                    "})()"
                )
                cdp.click_js(
                    "[...document.querySelectorAll('button')].find(b => b.textContent.trim() === '发送')"
                )
                landed = wait_for(
                    lambda: "我是假模型" in (cdp.eval("document.body.innerText") or "")
                )
                body = cdp.eval("document.body.innerText") or ""
                checks.append(
                    (
                        "the engine's streamed answer reaches the page",
                        bool(landed),
                        body[-120:].replace("\n", " / "),
                    )
                )
                checks.append(("the turn counts twice (user + answer)", "2 轮" in body, ""))
                checks.append(
                    (
                        "the status line returns to ready",
                        "就绪" in body and "正在回答" not in body,
                        "",
                    )
                )

                noise = "<svg> attribute viewBox: Unexpected end of attribute"
                errors = [error for error in console_errors(cdp) if noise not in error]
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)

    return report(checks, gate="RESKILL LIVE MODEL GATE")


if __name__ == "__main__":
    sys.exit(main())
