#!/usr/bin/env python3
"""Chat failure gate — a failed turn in a real browser.

The unit tests own the server's half: `_fail` writes one `chat.turn.failed` record carrying the turn
number, the store keeps the half answer plus the card, and the redrawn row is the card. What only a
browser answers is whether that card survives the channel: the reply slot is patched mid-stream, the
status line is replaced, and fluxen renders the `danger` text without throwing.

The page runs anonymously (`auth=False`), so nothing is persisted — the live row is what the browser
gets, which is exactly the part the unit test cannot see.

    python3 tools/gate_chat_error.py

Exit code 0 = gate passed.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from reflux.testing.cdp import console_errors, open_page, report  # noqa: E402

from reskill import chat  # noqa: E402
from reskill.app import build_app  # noqa: E402


class Boom:
    """A model that streams half an answer and then breaks, like a provider dropping mid-reply."""

    name = "boom"

    async def reply(self, context):
        yield "半句"
        raise RuntimeError("后端拒绝")


def wait_for(predicate, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            chat.settings.model_factory = lambda ctx: Boom()
            app = build_app(auth=False)
            with open_page(app=app, path="/chat", settle=0.8) as (cdp, _base):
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
                cdp.click_js("[...document.querySelectorAll('button')].find(b => b.textContent.trim() === '发送')")
                landed = wait_for(lambda: "⚠️ 模型出错" in (cdp.eval("document.body.innerText") or ""))
                body = cdp.eval("document.body.innerText") or ""
                checks.append(
                    (
                        "a failed turn reaches the page as text",
                        bool(landed),
                        body[-100:].replace("\n", " / "),
                    )
                )
                checks.append(("the error names its turn", "第 1 轮" in body, ""))
                checks.append(
                    (
                        "the status line says it failed",
                        "出错：RuntimeError" in body,
                        "",
                    )
                )

                # The renderer's check icon is an `<svg>` with an empty `viewBox`; Chromium logs one
                # error per render. That is fluxen's, not the page's — any other error still fails.
                noise = "<svg> attribute viewBox: Unexpected end of attribute"
                errors = [error for error in console_errors(cdp) if noise not in error]
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)

    return report(checks, gate="RESKILL CHAT ERROR GATE")


if __name__ == "__main__":
    sys.exit(main())
