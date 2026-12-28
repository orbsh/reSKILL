#!/usr/bin/env python3
"""Login modal gate — the login surface is a viewport layer with a mask, not a grid row.

The unit tests own the shape: `layout.shell` mounts a `frame` at `place="viewport"` whose
explicit `open` reads the `auth` slot, and the credential marker has its own slot. What only a
browser answers is the sheet the user sees: opening the login surface must not move the header
or the body (it is positioned out of flow), the layer must cover the viewport with the renderer's
mask behind it, clicking the mask clears the bound slot and closes it, and a successful login
closes the surface while leaving the credential marker in the DOM.

    python3 tools/gate_login_modal.py

Exit code 0 = gate passed.
"""

from __future__ import annotations

import json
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

NOISE = "<svg> attribute viewBox: Unexpected end of attribute"

GEOMETRY = """(() => {
  const box = (id) => {
    const el = document.getElementById(id);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return [r.left, r.top, r.width, r.height];
  };
  return {header: box('layout-header'), body: box('layout-body')};
})()"""

LAYER = """(() => {
  const root = document.getElementById('layout-auth-layer');
  if (!root) return null;
  const el = root.matches('.layer') ? root : root.querySelector('.layer');
  if (!el) return null;
  const box = (id) => {
    const target = document.getElementById(id);
    if (!target) return null;
    const r = target.getBoundingClientRect();
    return [r.left, r.top, r.width, r.height];
  };
  const style = getComputedStyle(el);
  const rect = el.getBoundingClientRect();
  const mask = getComputedStyle(el, '::before');
  return {
    display: style.display,
    position: style.position,
    x: rect.left, y: rect.top, w: rect.width, h: rect.height,
    vw: innerWidth, vh: innerHeight,
    cardBox: box('layout-auth'),
    maskContent: mask.content,
    maskBackground: mask.backgroundColor,
    maskBlur: mask.backdropFilter,
    card: !!document.getElementById('auth-form'),
  };
})()"""


def wait_for(predicate, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.04)
    return predicate()


def click_label(cdp, label: str) -> None:
    # Nav entries are links now (reflux ADR 0072), while the login form's confirm is a button.
    cdp.click_js(
        "[...document.querySelectorAll('.button, .link, a')]"
        f".filter(el => (el.innerText || '').trim() === {json.dumps(label)})[0]"
    )


def same(left, right) -> bool:
    """Two boxes agree within half a pixel."""
    if not left or not right:
        return False
    return all(abs(a - b) <= 0.5 for a, b in zip(left, right))


def click_at(cdp, x: float, y: float) -> None:
    for kind, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
        cdp.call(
            "Input.dispatchMouseEvent",
            type=kind,
            x=x,
            y=y,
            button="left",
            buttons=buttons,
            clickCount=1,
        )


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            app = build_app()
            with open_page(app=app, path="/", settle=0.8) as (cdp, _base):
                ready = wait_for(lambda: "对话" in (cdp.eval("document.body.innerText") or ""))
                base = cdp.eval(GEOMETRY)
                hidden = cdp.eval(LAYER)
                checks.append(
                    (
                        "the shell draws with no login layer",
                        bool(ready) and bool(base) and (hidden or {}).get("display") == "none",
                        f"geometry={base} layer={None if hidden is None else hidden.get('display')}",
                    )
                )
                if not ready or not base:
                    return report(checks, gate="RESKILL LOGIN MODAL GATE")

                click_label(cdp, "对话")
                shown = wait_for(
                    lambda: (lambda got: got if got and got.get("display") != "none" else None)(
                        cdp.eval(LAYER)
                    )
                )
                after = cdp.eval(GEOMETRY)
                checks.append(
                    (
                        "opening the login surface floats a fixed layer over the viewport",
                        bool(shown)
                        and shown.get("position") == "fixed"
                        and abs(shown.get("w", 0) - shown.get("vw", -1)) <= 1
                        and abs(shown.get("h", 0) - shown.get("vh", -1)) <= 1
                        and bool(shown.get("card")),
                        json.dumps(shown, ensure_ascii=False),
                    )
                )
                checks.append(
                    (
                        "the mask is the renderer's layer pseudo-element, tinted and blurred",
                        bool(shown)
                        and shown.get("maskContent") not in ("none", "normal", "")
                        and shown.get("maskBackground") not in ("rgba(0, 0, 0, 0)", "transparent", "")
                        and "blur" in str(shown.get("maskBlur", "")),
                        f"content={shown.get('maskContent')!r} bg={shown.get('maskBackground')!r} "
                        f"blur={shown.get('maskBlur')!r}"
                        if shown
                        else "no layer",
                    )
                )
                card_box = (shown or {}).get("cardBox") or [0, 0, 0, 0]
                center_x = card_box[0] + card_box[2] / 2
                center_y = card_box[1] + card_box[3] / 2
                checks.append(
                    (
                        "the login card is centred horizontally in the full-screen layer",
                        bool(shown)
                        and bool(card_box[2])
                        and abs(center_x - shown.get("vw", 0) / 2) <= 1,
                        f"card={card_box} vw={(shown or {}).get('vw')} center_x={center_x}",
                    )
                )
                checks.append(
                    (
                        "the login card is centred vertically in the full-screen layer",
                        bool(shown)
                        and bool(card_box[3])
                        and abs(center_y - shown.get("vh", 0) / 2) <= 1,
                        f"card={card_box} vh={(shown or {}).get('vh')} center_y={center_y}",
                    )
                )
                checks.append(
                    (
                        "opening the login surface moves neither header nor body",
                        same(base.get("header"), (after or {}).get("header"))
                        and same(base.get("body"), (after or {}).get("body")),
                        f"before={base} after={after}",
                    )
                )

                # The login is a gate: clicking the blurred corner must not clear the bound slot
                # unless the deployment opts in with `[extension.layout] login_dismiss = true`.
                click_at(cdp, 8, 8)
                time.sleep(0.4)
                still = cdp.eval(LAYER) or {}
                checks.append(
                    (
                        "a click on the mask leaves the login open by default",
                        still.get("display") != "none" and bool(still.get("card")),
                        f"display={still.get('display')!r} card={still.get('card')}",
                    )
                )

                # The static deployment accepts the form; the login closes the surface and the
                # credential marker appears in its own slot (hidden, reachable in the DOM).
                click_label(cdp, "继续")
                closed = wait_for(
                    lambda: (cdp.eval(LAYER) or {}).get("display") == "none"
                )
                token = (cdp.eval("document.getElementById('reflux:token')?.textContent || ''") or "").strip()
                checks.append(
                    (
                        "a successful login closes the layer and leaves the token marker",
                        bool(closed) and bool(token) and bool(
                            cdp.eval("!!document.getElementById('layout-token')")
                        ),
                        f"display={(cdp.eval(LAYER) or {}).get('display')!r} token={'yes' if token else 'no'}",
                    )
                )
                checks.append(
                    (
                        "the login also leaves header and body where they started",
                        same(base.get("header"), (cdp.eval(GEOMETRY) or {}).get("header"))
                        and same(base.get("body"), (cdp.eval(GEOMETRY) or {}).get("body")),
                        f"geometry={cdp.eval(GEOMETRY)}",
                    )
                )

                errors = [error for error in console_errors(cdp) if NOISE not in error]
                checks.append(("the page logged no console errors", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)

    return report(checks, gate="RESKILL LOGIN MODAL GATE")


if __name__ == "__main__":
    sys.exit(main())
