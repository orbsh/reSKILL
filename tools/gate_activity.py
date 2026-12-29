#!/usr/bin/env python3
"""Activity strip gate — header centre feed, hover panel geometry and live updates."""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from reflux.sdk import h
from reflux.testing.cdp import console_errors, open_page, report

from reskill.app import build_app
from reskill.core.config import settings as core_settings
from reskill.ext import activity
from reskill.id_color import id_color


def wait_for(predicate, timeout: float = 6.0):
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
            core_settings.auth.mode = "dev"
            settings = core_settings.model_copy(deep=True)
            settings.extensions.enabled = ["auth", "layout", "settings"]
            settings.extension = dict(settings.extension or {})
            settings.extension["auth"] = {"mode": "dev"}
            settings.extension["settings"] = {"path": str(Path(where) / ".reskill-settings.json")}
            app = build_app(settings=settings)
            feed = activity.feed(app)
            feed.set(
                activity.ActivityItem(
                    key="job:one",
                    kind="job",
                    owner_id="local-user",
                    glyph="●",
                    active=True,
                    detail=lambda: h.text("第一条运行详情"),
                    href="/jobs",
                )
            )
            feed.set(
                activity.ActivityItem(
                    key="job:two",
                    kind="job",
                    owner_id="local-user",
                    glyph="●",
                    detail="第二条详情",
                    href="/jobs",
                )
            )

            with open_page(app=app, path="/settings", settle=0.8) as (cdp, _base):
                drawn = wait_for(
                    lambda: (
                        cdp.eval("document.querySelectorAll('.rx-activity-strip > .rx-activity-item').length")
                        or 0
                    )
                    == 2
                )
                checks.append(("the centre strip receives feed rows", drawn, ""))
                count = cdp.eval("document.querySelectorAll('.rx-activity-strip > .rx-activity-item').length") or 0
                checks.append(("only current items are rendered as rows", count == 2, f"count={count}"))
                geom = cdp.eval(
                    "(() => { const r = [...document.querySelectorAll('.rx-activity-strip > .rx-activity-item')]"
                    ".map(e => { const b = e.getBoundingClientRect(); return [Math.round(b.width), Math.round(b.height)]; });"
                    " const hd = document.getElementById('layout-status').getBoundingClientRect();"
                    " return { rows: r, status: [Math.round(hd.width), Math.round(hd.height)] }; })()"
                ) or {}
                rows = geom.get("rows") or []
                checks.append(
                    (
                        "rows use a fixed compact footprint in the header centre",
                        len(rows) == 2 and all(w == 24 and h == 24 for w, h in rows),
                        str(geom),
                    )
                )

                box = cdp.box(".rx-activity-strip > .rx-activity-item:first-child")
                cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=box["x"], y=box["y"])
                shown = wait_for(
                    lambda: (cdp.eval("(() => { const p = document.querySelector('.rx-activity-panel');"
                    " return !!p && getComputedStyle(p).display !== 'none'; })()") or False)
                )
                panel = cdp.eval(
                    "(() => { const p = document.querySelector('.rx-activity-panel');"
                    " const item = document.querySelector('.rx-activity-strip > .rx-activity-item');"
                    " const pb = p.getBoundingClientRect(), ib = item.getBoundingClientRect();"
                    " return { text: p.innerText, top: pb.top, bottom: pb.bottom, left: pb.left,"
                    " right: pb.right, stripBottom: ib.bottom, vw: innerWidth, vh: innerHeight }; })()"
                ) or {}
                checks.append(
                    (
                        "hover opens the detail panel outside the strip",
                        bool(shown)
                        and "第一条运行详情" in str(panel.get("text", ""))
                        and panel.get("top", 0) >= panel.get("stripBottom", 0) - 1
                        and panel.get("left", 0) >= 0
                        and panel.get("right", 0) <= panel.get("vw", 0),
                        str(panel),
                    )
                )
                row_class = cdp.eval("document.querySelector('.rx-activity-strip > .rx-activity-item').className") or ""
                detail_class = cdp.eval(
                    "document.querySelector('.rx-activity-panel .rx-activity-detail-item').className"
                ) or ""
                color = id_color("job:one")
                checks.append(
                    (
                        "the same key keeps its generated id colour across strip and panel",
                        color in row_class and color in detail_class,
                        f"color={color} row={row_class} detail={detail_class}",
                    )
                )
                motion = cdp.eval(
                    "(() => { const g = document.querySelector('.rx-activity-item.rx-activity-breath .rx-activity-glyph');"
                    " return g ? { name: getComputedStyle(g).animationName } : null; })()"
                ) or {}
                checks.append(
                    (
                        "active items breathe",
                        "rx-activity-breathe" in str(motion.get("name", "")),
                        str(motion),
                    )
                )
                cdp.call(
                    "Emulation.setEmulatedMedia",
                    features=[{"name": "prefers-reduced-motion", "value": "reduce"}],
                )
                reduced = cdp.eval(
                    "(() => { const g = document.querySelector('.rx-activity-item.rx-activity-breath .rx-activity-glyph');"
                    " return g ? getComputedStyle(g).animationName : null; })()"
                )
                checks.append(
                    (
                        "reduced motion stops breathing",
                        reduced == "none",
                        f"animation={reduced}",
                    )
                )
                cdp.call("Emulation.setEmulatedMedia", features=[])

                cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=5, y=5)
                hidden = wait_for(
                    lambda: cdp.eval("(() => { const p = document.querySelector('.rx-activity-panel');"
                    " return !p || getComputedStyle(p).display === 'none'; })()") is True
                )
                feed.set(
                    activity.ActivityItem(
                        key="job:one",
                        kind="job",
                        owner_id="local-user",
                        glyph="●",
                        active=False,
                        detail="更新后的隐藏详情",
                        href="/jobs",
                    )
                )
                updated = wait_for(
                    lambda: (
                        cdp.eval(
                            "(() => { const p = document.querySelector('.rx-activity-panel');"
                            " return !!p && p.textContent.includes('更新后的隐藏详情'); })()"
                        )
                        or False
                    )
                )
                cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=box["x"], y=box["y"])
                reopened = wait_for(
                    lambda: cdp.eval(
                        "(() => { const p = document.querySelector('.rx-activity-panel');"
                        " return !!p && getComputedStyle(p).display !== 'none'"
                        " && p.innerText.includes('更新后的隐藏详情'); })()"
                    ) is True
                )
                checks.append(
                    (
                        "a hidden panel updates in place and shows the new detail on reopen",
                        bool(hidden) and bool(updated) and bool(reopened),
                        f"hidden={hidden} updated={updated} reopened={reopened}",
                    )
                )

                feed.remove("job:one")
                removed = wait_for(
                    lambda: (cdp.eval("document.querySelectorAll('.rx-activity-strip > .rx-activity-item').length") or 0) == 1
                )
                checks.append(("removing a feed key removes its row", bool(removed), ""))
                before = cdp.eval(
                    "(() => { const b = document.querySelector('.rx-activity-strip > .rx-activity-item');"
                    " return b ? b.getBoundingClientRect().x : null; })()"
                )
                feed.set(
                    activity.ActivityItem(
                        key="job:three",
                        kind="job",
                        owner_id="local-user",
                        glyph="●",
                        detail="第三条详情",
                        href="/jobs",
                        order=3.0,
                    )
                )
                appended = wait_for(
                    lambda: (cdp.eval("document.querySelectorAll('.rx-activity-strip > .rx-activity-item').length") or 0) == 2
                )
                after = cdp.eval(
                    "(() => { const b = document.querySelector('.rx-activity-strip > .rx-activity-item');"
                    " return b ? b.getBoundingClientRect().x : null; })()"
                )
                checks.append(
                    (
                        "appending a row leaves earlier rows in place",
                        bool(appended) and before is not None and before == after,
                        f"before={before} after={after}",
                    )
                )
                feed.remove("job:three")
                checks.append(("the page logs no console errors", not console_errors(cdp), ""))
        finally:
            os.chdir(home)
    return report(checks, gate="ACTIVITY GATE")


if __name__ == "__main__":
    raise SystemExit(main())
