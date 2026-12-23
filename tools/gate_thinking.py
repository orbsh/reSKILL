#!/usr/bin/env python3
"""Thinking gate — the model's thinking draws in the small muted face in a real browser.

The unit tests own the data half (`tests/test_chat.py`: the reasoning delta stays out of the answer
text, streams into the views slot, and rides the envelope as `kind: thinking`). What only a browser
answers is whether the node actually draws small and grey: the reply slot is patched mid-stream and
fluxen renders `variant="muted"` plus the `text-sm` utility on the markdown text node.

    python3 tools/gate_thinking.py

Exit code 0 = gate passed.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from reflux.testing.cdp import console_errors, open_page, report  # noqa: E402

from reskill import chat  # noqa: E402
from reskill.app import build_app  # noqa: E402
from reskill.core.events import (  # noqa: E402
    ReasoningContentDeltaEvent,
    ToolCallCompletedEvent,
    ToolCallStartedEvent,
)


class Thinker:
    """A model that thinks, calls a skill, and then answers."""

    name = "thinker"

    async def reply(self, context):
        yield ReasoningContentDeltaEvent("先想一下再回答")
        tool = SimpleNamespace(tool_name="search", tool_args={"q": "rust"})
        yield ToolCallStartedEvent(tool=tool)
        yield ToolCallCompletedEvent(
            tool=SimpleNamespace(tool_name="search", tool_args={"q": "rust"}, result="三条结果", is_error=False)
        )
        yield "这是答案"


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
            chat.settings.model_factory = lambda ctx: Thinker()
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
                landed = wait_for(lambda: "先想一下再回答" in (cdp.eval("document.body.innerText") or ""))
                checks.append(("the thinking text lands", bool(landed), ""))

                info = cdp.eval(
                    "(() => {"
                    " const el = document.querySelector('.text-sm');"
                    " const answer = document.querySelector('.text.col.markdown:not(.text-sm)');"
                    " if (!el || !answer) return null;"
                    " const cs = getComputedStyle(el);"
                    " const acs = getComputedStyle(answer);"
                    " return {cls: el.className, text: el.textContent, size: cs.fontSize, color: cs.color,"
                    "   ansSize: acs.fontSize, ansColor: acs.color};"
                    "})()"
                )
                checks.append(("the thinking node carries text-sm + rx-muted", bool(info) and "rx-muted" in info["cls"] and "text-sm" in info["cls"], repr(info)))
                checks.append(("it draws smaller than the answer", bool(info) and info["size"] != info["ansSize"], repr(info)))
                checks.append(("it draws muted against the answer", bool(info) and info["color"] != info["ansColor"], repr(info)))

                row = cdp.eval(
                    "(() => {"
                    " const el = [...document.querySelectorAll('.text')].find(d => d.textContent.trim() === '✓ search · rust');"
                    " const answer = document.querySelector('.text.col.markdown:not(.text-sm)');"
                    " if (!el || !answer) return null;"
                    " const cs = getComputedStyle(el);"
                    " const acs = getComputedStyle(answer);"
                    " return {cls: el.className, size: cs.fontSize, color: cs.color,"
                    "   ansSize: acs.fontSize, ansColor: acs.color};"
                    "})()"
                )
                checks.append(("the skill action row carries text-sm + rx-muted", bool(row) and "rx-muted" in row["cls"] and "text-sm" in row["cls"], repr(row)))
                checks.append(("the action row draws smaller than the answer", bool(row) and row["size"] != row["ansSize"], repr(row)))
                checks.append(("the action row draws muted against the answer", bool(row) and row["color"] != row["ansColor"], repr(row)))

                noise = "<svg> attribute viewBox: Unexpected end of attribute"
                errors = [error for error in console_errors(cdp) if noise not in error]
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)
    return report(checks, gate="RESKILL THINKING GATE")


if __name__ == "__main__":
    sys.exit(main())
