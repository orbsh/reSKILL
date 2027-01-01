#!/usr/bin/env python3
"""Chat scroll gate — switching conversations lands at the bottom of the message list.

    python3 tools/gate_chat_scroll.py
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

from reskill.app import build_app  # noqa: E402
from reskill.core.config import settings as core_settings  # noqa: E402
from reskill.extensions.channel.store import SQLiteChannelStore  # noqa: E402


def wait_for(predicate, timeout: float = 6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def state(cdp):
    return cdp.eval(
        "(() => { const m = document.getElementById('messages'); if (!m) return null;"
        " return {top: Math.round(m.scrollTop), max: Math.round(m.scrollHeight - m.clientHeight),"
        " tail: m.dataset.atTail, first: (m.querySelector('[data-role]')?.innerText || '').slice(0, 12)}; })()"
    ) or {}


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            core_settings.auth.mode = "dev"
            path = str((Path(where) / ".reskill/channels.sqlite3").resolve())
            store = SQLiteChannelStore(path)
            old = store.create("local-user", "旧会话")
            for i in range(30):
                store.append(old.id, "local-user", "user" if i % 2 else "assistant", f"旧消息 {i} " + "内容 " * 20)
            time.sleep(0.02)
            new = store.create("local-user", "新会话")
            for i in range(30):
                store.append(new.id, "local-user", "user" if i % 2 else "assistant", f"新消息 {i} " + "内容 " * 20)
            store.close()
            settings = core_settings.model_copy(deep=True)
            settings.extensions.enabled = ["auth", "layout", "chat", "channel", "skills_tree"]
            settings.extension = dict(settings.extension or {})
            settings.extension["auth"] = {"mode": "dev"}
            settings.extension["channel"] = {"path": path}
            app = build_app(settings=settings)
            with open_page(app=app, path="/chat", settle=1.0) as (cdp, _base):
                cdp.call("Emulation.setDeviceMetricsOverride", width=1000, height=600, deviceScaleFactor=1, mobile=False)
                time.sleep(0.4)
                drawn = wait_for(lambda: "新消息" in (cdp.eval("document.getElementById('messages')?.innerText") or ""))
                checks.append(("the chat opens with the latest conversation", bool(drawn), ""))
                first = state(cdp)
                checks.append(
                    (
                        "the conversation opens at the tail",
                        first.get("max", 0) > 0 and first.get("top") == first.get("max") and first.get("tail") == "1",
                        str(first),
                    )
                )
                cdp.eval("document.getElementById('messages').scrollTop = 0;")
                time.sleep(0.2)
                up = state(cdp)
                checks.append(("scrolling up leaves the tail", up.get("top") == 0 and up.get("tail") == "0", str(up)))
                cdp.eval("[...document.querySelectorAll('.channel-row')].find(x => x.innerText.includes('旧会话')).click()")
                switched = wait_for(
                    lambda: "旧消息" in (cdp.eval("document.getElementById('messages')?.innerText") or "")
                )
                time.sleep(0.4)
                old_state = state(cdp)
                checks.append(
                    (
                        "switching to an older conversation scrolls to its bottom",
                        bool(switched)
                        and old_state.get("max", 0) > 0
                        and old_state.get("top") == old_state.get("max")
                        and old_state.get("tail") == "1"
                        and str(old_state.get("first", "")).startswith("旧消息"),
                        str(old_state),
                    )
                )
                cdp.eval("document.getElementById('messages').scrollTop = 0;")
                time.sleep(0.2)
                cdp.eval("[...document.querySelectorAll('.channel-row')].find(x => x.innerText.includes('新会话')).click()")
                wait_for(lambda: "新消息" in (cdp.eval("document.getElementById('messages')?.innerText") or ""))
                time.sleep(0.4)
                back = state(cdp)
                checks.append(
                    (
                        "switching back scrolls to the bottom even after reading up",
                        back.get("max", 0) > 0
                        and back.get("top") == back.get("max")
                        and back.get("tail") == "1"
                        and str(back.get("first", "")).startswith("新消息"),
                        str(back),
                    )
                )
                errors = console_errors(cdp)
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors}"))
        finally:
            pass
    return report(checks, gate="CHAT SCROLL")


if __name__ == "__main__":
    raise SystemExit(main())
