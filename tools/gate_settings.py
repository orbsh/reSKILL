#!/usr/bin/env python3
"""Settings gate — reSKILL's `/settings` in a real browser.

The unit tests own the server's half (unpacking the group, the whitelist, the ranges, the throttled
write). What only a browser answers is the half the page itself owns: that every token gets a row
(the colour branch once called a builder reflux had dropped, and the page raised on draw),
that a colour is a `picker` kind with a face and a three-number panel, and that a change crosses the
channel and reaches the store.

The whole run happens in a scratch directory: the settings extension points its store at
`.reskill-settings.json` from its own config when it registers, so the working directory is the honest
knob — and nothing this gate writes can land in the repository.

    python3 tools/gate_settings.py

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
from reskill.extensions.settings import page as settings_page  # noqa: E402

PAGE = "/settings"
LIGHT, CHROMA, HUE = 0.55, 0.2, 250.0
TRIPLE = "0.55 0.2 250"
STORE = Path(".reskill-settings.json")


def wait_for(predicate, timeout: float = 6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return predicate()


def attr(cdp, name: str) -> str:
    return cdp.eval(f"(document.getElementById('main').getAttribute('data-{name}') || '')") or ""


def norm(triple: str) -> str:
    """The triple the way the server writes it back (`:g` per term), so a comparison survives formatting."""
    try:
        return " ".join(f"{float(term):g}" for term in triple.split())
    except ValueError:
        return triple


def custom(cdp, name: str) -> str:
    return (cdp.eval(f"(getComputedStyle(document.getElementById('main')).getPropertyValue('--{name}') || '').trim()")) or ""


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            app = build_app(auth=False)
            with open_page(app=app, path=PAGE, settle=0.8) as (cdp, _base):
                drawn = wait_for(lambda: "设置" in (cdp.eval("document.body.innerText") or ""))
                text = cdp.eval("document.body.innerText") or ""
                token_count = len(settings_page.TOKENS)
                missing = [name for name in settings_page.TOKENS if name not in text]
                checks.append(
                    (
                        f"every one of the {token_count} tokens has a row",
                        bool(drawn and not missing),
                        f"missing={missing}",
                    )
                )

                expected_colours = sum(
                    1 for kind in settings_page.TOKENS.values() if kind == "color"
                )
                expected_folded = sum(
                    1 for kind in settings_page.TOKENS.values() if kind == "keyword"
                ) + 1  # the paper picker is separate from TOKENS
                expected_pickers = expected_colours + expected_folded
                colours = cdp.eval("document.querySelectorAll('#settings-page .color').length") or 0
                pickers = cdp.eval("document.querySelectorAll('#settings-page .picker').length") or 0
                checks.append(
                    (
                        f"{expected_colours} colour fields and {expected_folded} folded pickers",
                        colours == expected_colours and pickers == expected_pickers,
                        f"colour={colours}/{expected_colours} picker={pickers}/{expected_pickers}",
                    )
                )
                unset_faces = cdp.eval(
                    "document.querySelectorAll('#settings-page .color-face.is-unset').length"
                ) or 0
                ghost = cdp.eval(
                    "(() => { const face = document.querySelector('#setting-accent .color-face');"
                    " if (!face) return null; const lit = face.querySelector('.color-literal');"
                    " const chip = face.querySelector('.color-head > div:first-child');"
                    " const ls = getComputedStyle(lit); const cs = getComputedStyle(chip);"
                    " return {cls: face.className, text: (lit.innerText || '').trim(),"
                    " color: ls.color, chipBorder: cs.borderTopStyle, chipBg: cs.backgroundColor}; })()"
                ) or {}
                checks.append(
                    (
                        "unset colour fields show the default as a muted ghost value",
                        unset_faces == expected_colours
                        and "is-unset" in ghost.get("cls", "")
                        and ghost.get("text", "").startswith("oklch(")
                        and ghost.get("text") != "—"
                        and ghost.get("chipBorder") == "dashed",
                        str({"unset": unset_faces, "ghost": ghost}),
                    )
                )

                keyword = cdp.eval(
                    "(() => { const root = document.querySelector('#setting-border-style .picker');"
                    " if (!root) return null; const trigger = root.querySelector('.picker-trigger');"
                    " const mark = root.querySelector('.picker-state-mark');"
                    " return {state: root.getAttribute('data-state'), picker: root.hasAttribute('data-picker'),"
                    " trigger: (trigger ? trigger.innerText : '').trim(),"
                    " cls: trigger ? trigger.className : '',"
                    " ghost: !!root.querySelector('.picker-ghost'),"
                    " mark: mark ? getComputedStyle(mark).display : null,"
                    " native: !!root.querySelector('select')}; })()"
                ) or {}
                checks.append(
                    (
                        "the folded keyword picker shows its default as a muted ghost picker",
                        keyword.get("state") == "unset"
                        and keyword.get("picker") is True
                        and keyword.get("trigger", "").startswith("solid")
                        and "is-unset" in keyword.get("cls", "")
                        and keyword.get("ghost") is True
                        and keyword.get("mark") == "none"
                        and keyword.get("native") is False,
                        str(keyword),
                    )
                )
                cdp.click_js("document.querySelector('#setting-border-style .picker-trigger')")
                keyword_menu = wait_for(
                    lambda: bool(cdp.eval("document.querySelectorAll('#setting-border-style .picker-row').length"))
                )
                keyword_rows = cdp.eval(
                    "(() => { const rows = [...document.querySelectorAll('#setting-border-style .picker-row')];"
                    " return {count: rows.length, tags: rows.map(r => r.tagName), menu: !!document.querySelector('#setting-border-style .picker-menu')}; })()"
                ) or {}
                checks.append(
                    (
                        "the keyword menu is the current flat picker-row menu",
                        bool(keyword_menu) and keyword_rows.get("count") == len(settings_page.KEYWORDS)
                        and all(tag == "DIV" for tag in keyword_rows.get("tags", []))
                        and keyword_rows.get("menu") is True,
                        str(keyword_rows),
                    )
                )
                cdp.eval(
                    "(() => { const row = [...document.querySelectorAll('#setting-border-style .picker-row')]"
                    ".find(r => (r.innerText || '').trim() === 'dashed'); if (row) row.click(); })()"
                )
                keyword_custom = wait_for(
                    lambda: cdp.eval(
                        "document.querySelector('#setting-border-style .picker')?.getAttribute('data-state') === 'custom'"
                    )
                )
                keyword_mark = cdp.eval(
                    "(() => { const mark = document.querySelector('#setting-border-style .picker-state-mark');"
                    " return mark ? getComputedStyle(mark).display : null; })()"
                )
                checks.append(
                    (
                        "choosing a keyword shows the custom state and dot",
                        bool(keyword_custom) and keyword_mark not in (None, "none", ""),
                        f"custom={keyword_custom} mark={keyword_mark}",
                    )
                )
                cdp.click_js("document.querySelector('#setting-border-style .picker-trigger')")
                wait_for(
                    lambda: bool(cdp.eval("document.querySelectorAll('#setting-border-style .picker-row').length"))
                )
                cdp.eval(
                    "(() => { const row = [...document.querySelectorAll('#setting-border-style .picker-row')]"
                    ".find(r => (r.innerText || '').trim() === 'solid'); if (row) row.click(); })()"
                )
                keyword_default = wait_for(
                    lambda: cdp.eval(
                        "document.querySelector('#setting-border-style .picker')?.getAttribute('data-state') === 'default'"
                    )
                )
                checks.append(
                    (
                        "choosing the default keyword shows the explicit default state",
                        bool(keyword_default),
                        f"default={keyword_default}",
                    )
                )

                # A colour is a `picker` kind (ADR 0052): a face, and behind it three numbers. Clicking is
                # how a person opens it; a real mouse event, not a synthetic `.click()` on the node.
                # The row is addressed by its token: the first colour is `primary`, while the check below
                # writes `accent` and reads the stored key back.
                cdp.click_js("document.querySelector('#setting-accent .color')")
                panel = wait_for(
                    lambda: bool(cdp.eval("!!document.querySelector('#settings-page .color-panel')"))
                )
                boxes = cdp.eval("document.querySelectorAll('#settings-page .color-panel input[type=number]').length") or 0
                checks.append(
                    (
                        "the colour field opens a panel with L, C and H",
                        bool(panel) and boxes == 3,
                        f"panel={panel} numbers={boxes}",
                    )
                )

                typed = cdp.eval(
                    "(() => {"
                    " const panel = document.querySelector('#settings-page .color-panel');"
                    " if (!panel) return null;"
                    " const boxes = panel.querySelectorAll('input[type=number]');"
                    f" const want = [{LIGHT}, {CHROMA}, {HUE}];"
                    " for (let i = 0; i < 3 && i < boxes.length; i++) {"
                    "   boxes[i].value = String(want[i]);"
                    "   boxes[i].dispatchEvent(new Event('input', {bubbles: true}));"
                    " }"
                    " panel.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                    " return true;"
                    "})()"
                )
                packed = wait_for(lambda: norm(attr(cdp, "accent")) == TRIPLE)
                value = custom(cdp, "accent")
                swatch = cdp.eval(
                    "(() => {"
                    " const el = document.getElementById('here-accent');"
                    " if (!el) return null;"
                    " const ref = document.createElement('div');"
                    " ref.style.backgroundColor = 'var(--accent)';"
                    " document.getElementById('main').appendChild(ref);"
                    " const out = {bg: getComputedStyle(el).backgroundColor,"
                    "  want: getComputedStyle(ref).backgroundColor,"
                    "  cls: el.className, style: el.getAttribute('style') || ''};"
                    " ref.remove(); return out;"
                    "})()"
                ) or {}
                checks.append(
                    (
                        "the panel packs the triple, the region turns oklch, the swatch follows by class",
                        bool(typed and packed)
                        and value.startswith("oklch(")
                        and swatch.get("bg") == swatch.get("want")
                        and "rx-swatch-accent" in swatch.get("cls", "")
                        and not swatch.get("style"),
                        f"data-accent={attr(cdp, 'accent')!r} --accent={value!r} swatch={swatch}",
                    )
                )
                accent_state = cdp.eval(
                    "(() => { const root = document.querySelector('#setting-accent .color');"
                    " const face = root && root.querySelector('.color-face');"
                    " if (!root || !face) return null; const dot = getComputedStyle(face.querySelector('.color-head'), '::after');"
                    " return {state: root.getAttribute('data-state'), cls: face.className,"
                    " dot: dot.backgroundColor, content: dot.content}; })()"
                ) or {}
                checks.append(
                    (
                        "an explicitly set colour shows the custom state and dot",
                        accent_state.get("state") == "custom"
                        and "is-custom" in accent_state.get("cls", "")
                        and accent_state.get("content") not in (None, "none", "normal", ""),
                        str(accent_state),
                    )
                )
                # Set border-color to its core default explicitly: it must render as the explicit
                # "default" state (solid value + neutral dot), not as unset.
                cdp.click_js("document.querySelector('#setting-border-color .color')")
                wait_for(lambda: bool(cdp.eval("!!document.querySelector('#settings-page .color-panel')")))
                cdp.eval(
                    "(() => { const panel = document.querySelector('#settings-page .color-panel');"
                    " if (!panel) return null; const boxes = panel.querySelectorAll('input[type=number]');"
                    " const want = [0.93, 0, 0];"
                    " for (let i = 0; i < 3 && i < boxes.length; i++) {"
                    "   boxes[i].value = String(want[i]);"
                    "   boxes[i].dispatchEvent(new Event('input', {bubbles: true}));"
                    " }"
                    " panel.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                    " return true; })()"
                )
                default_state = wait_for(
                    lambda: cdp.eval(
                        "(() => { const face = document.querySelector('#setting-border-color .color-face');"
                        " return face ? face.classList.contains('is-default') : false; })()"
                    )
                )
                explicit_default = cdp.eval(
                    "(() => { const face = document.querySelector('#setting-border-color .color-face');"
                    " return face ? {cls: face.className, text: (face.querySelector('.color-literal').innerText || '').trim()} : null; })()"
                ) or {}
                checks.append(
                    (
                        "a colour explicitly set to its default shows the default state (not unset)",
                        bool(default_state) and "is-default" in explicit_default.get("cls", ""),
                        str(explicit_default),
                    )
                )

                # The uplink: the extension's `on_config` merges it, and the store writes on its 0.35s
                # throttle. The file, not the object, is the evidence — the extension owns the instance.
                written = wait_for(lambda: STORE.exists(), timeout=6.0)
                stored: dict = {}
                if STORE.exists():
                    try:
                        stored = json.loads(STORE.read_text(encoding="utf-8"))
                    except ValueError:
                        stored = {}
                checks.append(
                    (
                        "the uplink merged it and the store hit the disk",
                        bool(written) and stored.get("accent") == TRIPLE
                        and stored.get("border-color") == "0.93 0 0"
                        and stored.get("border-style") == "solid",
                        f"accent={stored.get('accent')!r} border-color={stored.get('border-color')!r} border-style={stored.get('border-style')!r} file={STORE.name}",
                    )
                )

                # The renderer's check icon is an `<svg>` with an empty `viewBox`, and Chromium logs one
                # error per render. That is fluxen's, not this page's; the filter names the exact message
                # so any other error still fails.
                noise = "<svg> attribute viewBox: Unexpected end of attribute"
                errors = [e for e in console_errors(cdp) if noise not in e]
                checks.append(("the page logged no console errors", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)

    return report(checks, gate="RESKILL SETTINGS GATE")


if __name__ == "__main__":
    sys.exit(main())
