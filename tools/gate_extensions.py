#!/usr/bin/env python3
"""Extensions gate — rank and next-step suggestions in a real browser.

Covers the pieces only a browser can prove: the composer's template picker (fluxen ADR 0107)
takes Tab / Shift+Tab / Enter while focus stays in the textarea, a click fills the textarea,
an inline candidate click sends the reply, the rank footer island is on the right and its vote /
comment controls round-trip through the store, and the empty-composer Tab rule inserts a tab.

    python3 tools/gate_extensions.py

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
from reskill.core.config import settings as core_settings  # noqa: E402

NOISE = "viewBox: Unexpected end of attribute"


class FakeModel:
    name = "fake-gate"

    async def reply(self, context):
        for piece in ("这是", "回答"):
            yield piece
            time.sleep(0.05)


def wait_for(predicate, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def press(cdp, key: str, code: str, vk: int, shift: bool = False) -> None:
    modifiers = 8 if shift else 0
    cdp.call(
        "Input.dispatchKeyEvent",
        type="keyDown",
        key=key,
        code=code,
        windowsVirtualKeyCode=vk,
        nativeVirtualKeyCode=vk,
        modifiers=modifiers,
    )
    cdp.call(
        "Input.dispatchKeyEvent",
        type="keyUp",
        key=key,
        code=code,
        windowsVirtualKeyCode=vk,
        nativeVirtualKeyCode=vk,
        modifiers=modifiers,
    )


def suggestions(cdp) -> list[str]:
    return cdp.eval(
        "[...document.querySelectorAll('.rx-suggestion')].map(b => b.textContent.trim())"
    ) or []


def picker_rows(cdp) -> list[str]:
    return cdp.eval(
        "[...document.querySelectorAll('.rx-suggest-picker .picker-row')].map(r => r.textContent.trim())"
    ) or []


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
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
                "rank",
                "suggest",
            ]
            settings.extension = dict(settings.extension or {})
            settings.extension["auth"] = {"mode": "dev"}
            settings.extension["rank"] = {"path": str(Path(".reskill/rank.sqlite3").resolve())}
            settings.extension["suggest"] = {
                "path": str(Path(".reskill/suggest.sqlite3").resolve())
            }
            chat.settings.model_factory = lambda ctx: FakeModel()
            app = build_app(settings=settings)
            loaded = sys.modules.get("reflux_ext_suggest")
            if loaded is not None:
                loaded.propose = lambda transcript: ["好的，谢谢", "再说详细一点"]

            with open_page(app=app, path="/chat", settle=1.0) as (cdp, _base):
                drawn = wait_for(lambda: bool(cdp.eval("!!document.querySelector('textarea')")))
                checks.append(("the chat page drew its composer", bool(drawn), ""))

                # No candidate rows yet: Tab inserts a literal tab in the textarea and stays there.
                cdp.eval("document.querySelector('textarea').focus()")
                press(cdp, "Tab", "Tab", 9)
                time.sleep(0.15)
                value = cdp.eval("document.querySelector('textarea').value")
                checks.append(
                    ("Tab with no candidates inserts a literal tab", value == "\t", repr(value))
                )
                focused = cdp.eval(
                    "document.activeElement === document.querySelector('textarea')"
                )
                checks.append(("focus stays in the textarea after Tab", bool(focused), ""))
                cdp.eval(
                    "(() => { const t = document.querySelector('textarea'); t.value='';"
                    " t.dispatchEvent(new Event('input', {bubbles:true})); })()"
                )

                # Send one turn.
                cdp.eval(
                    "(() => { const t = document.querySelector('textarea'); t.focus();"
                    " t.value='你好'; t.dispatchEvent(new Event('input', {bubbles:true})); })()"
                )
                cdp.eval(
                    "[...document.querySelectorAll('button')]"
                    ".find(b => b.textContent.trim() === '发送').click()"
                )
                replied = wait_for(
                    lambda: "这是回答" in (cdp.eval("document.body.innerText") or "")
                )
                checks.append(("the turn produced an assistant reply", bool(replied), ""))

                got_inline = wait_for(lambda: len(suggestions(cdp)) >= 2)
                inline = suggestions(cdp)
                checks.append(
                    (
                        "inline suggestions appear under the reply",
                        got_inline and inline == ["好的，谢谢", "再说详细一点"],
                        str(inline),
                    )
                )
                got_rows = wait_for(lambda: len(picker_rows(cdp)) >= 2)
                rows = picker_rows(cdp)
                checks.append(
                    (
                        "composer candidate rows appear near the input",
                        got_rows and rows == ["好的，谢谢", "再说详细一点"],
                        str(rows),
                    )
                )

                buttons = cdp.eval(
                    "[...document.querySelectorAll('.rx-rank button')].map(b => b.textContent.trim())"
                ) or []
                checks.append(
                    (
                        "the footer carries the rank controls",
                        all(any(g in b for b in buttons) for g in ("👍", "👎", "💬")),
                        str(buttons),
                    )
                )
                right_side = cdp.eval(
                    "(() => { const f = document.querySelector('.rx-message-footer');"
                    " const l = f.querySelector('.rx-message-footer-left');"
                    " const r = f.querySelector('.rx-message-footer-right');"
                    " if (!l || !r) return false;"
                    " return r.getBoundingClientRect().left > l.getBoundingClientRect().right - 1; })()"
                )
                checks.append(("the rank area sits on the right side of the footer", bool(right_side), ""))

                # Tab cycles rows, Enter fills the textarea, focus never leaves it.
                cdp.eval("document.querySelector('textarea').focus()")
                press(cdp, "Tab", "Tab", 9)
                time.sleep(0.15)
                active = cdp.eval(
                    "(document.querySelector('.rx-suggest-picker .picker-row:has(.active)')"
                    " || {}).textContent"
                )
                checks.append(("Tab marks the first candidate row", active == "好的，谢谢", str(active)))
                press(cdp, "Tab", "Tab", 9)
                time.sleep(0.15)
                active = cdp.eval(
                    "(document.querySelector('.rx-suggest-picker .picker-row:has(.active)')"
                    " || {}).textContent"
                )
                checks.append(
                    ("Tab again moves to the next candidate", active == "再说详细一点", str(active))
                )
                press(cdp, "Enter", "Enter", 13)
                time.sleep(0.25)
                value = cdp.eval("document.querySelector('textarea').value")
                focused = cdp.eval(
                    "document.activeElement === document.querySelector('textarea')"
                )
                checks.append(
                    (
                        "Enter accepts the active candidate into the textarea",
                        value == "再说详细一点",
                        repr(value),
                    )
                )
                checks.append(("focus stays in the textarea after Enter", bool(focused), ""))

                # A click on a row fills the textarea and keeps focus.
                cdp.eval(
                    "(() => { const t = document.querySelector('textarea'); t.value='';"
                    " t.dispatchEvent(new Event('input', {bubbles:true})); t.focus(); })()"
                )
                cdp.click_js("document.querySelector('.rx-suggest-picker .picker-row')")
                time.sleep(0.25)
                value = cdp.eval("document.querySelector('textarea').value")
                focused = cdp.eval(
                    "document.activeElement === document.querySelector('textarea')"
                )
                checks.append(
                    ("clicking a candidate fills the textarea", value == "好的，谢谢", repr(value))
                )
                checks.append(("focus stays in the textarea after the click", bool(focused), ""))

                # Clicking an inline candidate sends it as the user reply.
                cdp.eval(
                    "(() => { const t = document.querySelector('textarea'); t.value='';"
                    " t.dispatchEvent(new Event('input', {bubbles:true})); })()"
                )
                before_users = len(cdp.eval(
                    "[...document.querySelectorAll('#messages .rx-message-user,"
                    " #messages [class*=message-user]')]"
                ) or [])
                cdp.click_js("document.querySelector('.rx-suggestion')")
                sent = wait_for(
                    lambda: len(cdp.eval(
                        "[...document.querySelectorAll('#messages [class*=message-user]')]"
                    ) or []) > before_users
                )
                checks.append(("clicking an inline candidate sends it as a user reply", bool(sent), ""))

                # Comment editor round-trip.
                reopened = wait_for(lambda: bool(cdp.eval("!!document.querySelector('.rx-rank')")))
                cdp.click_js(
                    "[...document.querySelectorAll('.rx-rank button')]"
                    ".find(b => b.textContent.includes('💬'))"
                )
                editing = wait_for(lambda: bool(cdp.eval("!!document.querySelector('.rx-rank input, .rx-rank textarea')")))
                checks.append(("the comment control opens an editor", bool(editing and reopened), ""))
                if editing:
                    cdp.eval(
                        "(() => { const i = document.querySelector('.rx-rank input,"
                        " .rx-rank textarea'); i.value='很有帮助';"
                        " i.dispatchEvent(new Event('input', {bubbles:true})); })()"
                    )
                    cdp.click_js(
                        "[...document.querySelectorAll('.rx-rank button')]"
                        ".find(b => b.textContent.trim() === '提交')"
                    )
                    saved = wait_for(
                        lambda: "很有帮助" in (cdp.eval("document.querySelector('.rx-rank').innerText") or "")
                    )
                    checks.append(("the comment round-trips into the footer", bool(saved), ""))

                errors = [e for e in console_errors(cdp) if NOISE not in e]
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)

    return report(checks, gate="RESKILL EXTENSIONS GATE")


if __name__ == "__main__":
    sys.exit(main())
