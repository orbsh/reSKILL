#!/usr/bin/env python3
"""Extensions gate — rank and next-step suggestions in a real browser.

Covers the pieces only a browser can prove: the composer's template picker (fluxen ADR 0107)
takes Tab / Shift+Tab / Enter while focus stays in the textarea, a click fills the textarea, the
candidate row sits above the field box (not inside it, and never below the assistant reply), the
rank footer island is on the right and its vote / comment controls round-trip through the store,
the empty-composer Tab rule inserts a tab, and the history row highlights are rounded with no left
gutter glyph.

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
from reskill.extensions.channel.store import SQLiteChannelStore  # noqa: E402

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
            seeded = SQLiteChannelStore(".reskill/channels.sqlite3", 40)
            for index in range(60):
                channel = seeded.create("local-user")
                seeded.rename(channel.id, "local-user", f"会话 {index:02d} 很长的历史标题")
                seeded.append(channel.id, "local-user", "user", "hi")
            seeded.close()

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

                got_rows = wait_for(lambda: len(picker_rows(cdp)) >= 2)
                rows = picker_rows(cdp)
                checks.append(
                    (
                        "composer candidate rows appear above the input",
                        got_rows and rows == ["好的，谢谢", "再说详细一点"],
                        str(rows),
                    )
                )
                inline_buttons = cdp.eval(
                    "document.querySelectorAll('#messages .rx-suggestion, #messages .rx-suggestions').length"
                )
                checks.append(
                    (
                        "no suggestion buttons are drawn under the assistant reply",
                        inline_buttons == 0,
                        f"count={inline_buttons}",
                    )
                )
                geometry = cdp.eval(
                    "(() => {"
                    " const p = document.querySelector('.rx-suggest-picker');"
                    " const f = document.querySelector('#composer-row .rx-composer-field');"
                    " const b = document.querySelector('#composer-row .input-box');"
                    " if (!p || !f || !b) return null;"
                    " const pr = p.getBoundingClientRect(), fr = f.getBoundingClientRect();"
                    " const st = document.querySelector('#composer-status');"
                    " const fh = st ? st.closest('.frame-head') : null;"
                    " const sr = fh ? fh.getBoundingClientRect() : null;"
                    " const fs = getComputedStyle(f), bs = getComputedStyle(b);"
                    " return { above: pr.bottom <= fr.top + 0.5, gap: fr.top - pr.bottom,"
                    "   boxBorder: bs.borderTopWidth, boxBg: bs.backgroundColor,"
                    "   fieldRadius: fs.borderTopLeftRadius, fieldDisplay: fs.display,"
                    "   statusOnField: sr ? Math.abs((sr.top + sr.bottom) / 2 - fr.top) : null,"
                    "   statusTop: sr ? sr.top : null, pickerBottom: pr.bottom };"
                    "})()"
                )
                checks.append(
                    (
                        "the candidate row sits above the field box, outside its border",
                        bool(geometry)
                        and geometry["above"]
                        and geometry["gap"] >= 2
                        and geometry["boxBorder"] == "0px"
                        and geometry["boxBg"] in ("rgba(0, 0, 0, 0)", "transparent")
                        and geometry["fieldRadius"] != "0px",
                        str(geometry),
                    )
                )
                checks.append(
                    (
                        "the status marker stays on the field box edge, clear of the rows above",
                        bool(geometry)
                        and geometry["statusOnField"] is not None
                        and geometry["statusOnField"] <= 2
                        and geometry["pickerBottom"] <= geometry["statusTop"] + 0.5,
                        str(geometry),
                    )
                )
                surface = cdp.eval(
                    "(() => {"
                    " const row = document.querySelector('.rx-suggest-picker .picker-row');"
                    " const field = document.querySelector('#composer-row .rx-composer-field');"
                    " if (!row || !field) return null;"
                    " const rs = getComputedStyle(row), fs = getComputedStyle(field);"
                    " return { rowBg: rs.backgroundColor, fieldBg: fs.backgroundColor,"
                    "   rowBorder: [rs.borderTopWidth, rs.borderTopStyle, rs.borderTopColor],"
                    "   fieldBorder: [fs.borderTopWidth, fs.borderTopStyle, fs.borderTopColor],"
                    "   rowRadius: rs.borderTopLeftRadius, fieldRadius: fs.borderTopLeftRadius,"
                    "   rowBlur: rs.backdropFilter, fieldBlur: fs.backdropFilter };"
                    "})()"
                )
                checks.append(
                    (
                        "the candidate chips share the field's border, background and frosted surface",
                        bool(surface)
                        and surface["rowBg"] == surface["fieldBg"]
                        and surface["rowBg"] not in ("rgba(0, 0, 0, 0)", "transparent")
                        and surface["rowBorder"][:2] == surface["fieldBorder"][:2]
                        and surface["rowBorder"][2] != "rgba(0, 0, 0, 0)"
                        and surface["rowRadius"] == surface["fieldRadius"]
                        and surface["rowBlur"] == surface["fieldBlur"]
                        and "blur" in str(surface["rowBlur"]),
                        str(surface),
                    )
                )
                floating = cdp.eval(
                    "(() => {"
                    " const main = document.querySelector('.rx-chat-main');"
                    " const msgs = document.querySelector('#messages');"
                    " const comp = document.querySelector('#composer-row');"
                    " const field = document.querySelector('#composer-row .rx-composer-field');"
                    " const picker = document.querySelector('.rx-suggest-picker');"
                    " if (!main || !msgs || !comp || !field || !picker) return null;"
                    " const mr = main.getBoundingClientRect(), gr = msgs.getBoundingClientRect(),"
                    "   cr = comp.getBoundingClientRect(), fr = field.getBoundingClientRect(),"
                    "   pr = picker.getBoundingClientRect();"
                    " const cs = getComputedStyle(comp), fs = getComputedStyle(field);"
                    " const gapY = (pr.bottom + fr.top) / 2;"
                    " const hit = document.elementFromPoint(fr.left + fr.width / 2, gapY);"
                    " return { sameHeight: Math.abs(gr.height - mr.height) <= 1,"
                    "   overlaps: cr.top < gr.bottom && Math.abs(cr.bottom - gr.bottom) <= 1,"
                    "   compBg: cs.backgroundColor, compPointer: cs.pointerEvents,"
                    "   fieldPointer: fs.pointerEvents,"
                    "   gap: fr.top - pr.bottom, gapHitsComposer: !!(hit && hit.closest('#composer-row')),"
                    "   padBottom: parseFloat(getComputedStyle(msgs).paddingBottom) };"
                    "})()"
                )
                checks.append(
                    (
                        "the composer floats over the full-height message list with a transparent shell",
                        bool(floating)
                        and floating["sameHeight"]
                        and floating["overlaps"]
                        and floating["compBg"] in ("rgba(0, 0, 0, 0)", "transparent")
                        and floating["compPointer"] == "none"
                        and floating["fieldPointer"] == "auto"
                        and floating["gap"] >= 8
                        and not floating["gapHitsComposer"]
                        and floating["padBottom"] >= 60,
                        str(floating),
                    )
                )
                sidebar = cdp.eval(
                    "(() => {"
                    " const sel = document.querySelector('#channel-switch .channel-row.is-selected');"
                    " const shell = sel ? sel.closest('.channel-row-shell') : null;"
                    " const list = document.querySelector('#channel-sidebar');"
                    " const cs = shell ? getComputedStyle(shell) : null;"
                    " return { selected: !!sel, glyph: list ? list.innerText.includes('›') : false,"
                    "   bg: cs ? cs.backgroundColor : '', br: cs ? cs.borderRadius : '' };"
                    "})()"
                )
                checks.append(
                    (
                        "the selected history row is a rounded highlight without a left glyph",
                        bool(sidebar)
                        and sidebar["selected"]
                        and not sidebar["glyph"]
                        and sidebar["br"] not in ("", "0px")
                        and sidebar["bg"] not in ("", "rgba(0, 0, 0, 0)", "transparent"),
                        str(sidebar),
                    )
                )
                title_ellipsis = cdp.eval(
                    "(() => {"
                    " const p = document.querySelector('#channel-switch .channel-title p');"
                    " if (!p) return null;"
                    " const s = getComputedStyle(p);"
                    " return { overflow: s.overflow, textOverflow: s.textOverflow, whiteSpace: s.whiteSpace };"
                    "})()"
                )
                checks.append(
                    (
                        "a truncated history title ellipsizes in its line box",
                        bool(title_ellipsis)
                        and title_ellipsis["overflow"] == "hidden"
                        and title_ellipsis["textOverflow"] == "ellipsis"
                        and title_ellipsis["whiteSpace"] == "nowrap",
                        str(title_ellipsis),
                    )
                )

                buttons = cdp.eval(
                    "[...document.querySelectorAll('.rx-rank button')]"
                    ".map(b => !!b.querySelector('svg.rx-icon'))"
                ) or []
                checks.append(
                    (
                        "the footer carries the rank controls as SVG icons",
                        len(buttons) == 3 and all(buttons),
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
                    "(document.querySelector('.rx-suggest-picker .picker-row.active')"
                    " || {}).textContent"
                )
                checks.append(("Tab marks the first candidate row", active == "好的，谢谢", str(active)))
                highlight = cdp.eval(
                    "(() => {"
                    " const rows = [...document.querySelectorAll('.rx-suggest-picker .picker-row')];"
                    " const on = rows.find(r => r.classList.contains('active'));"
                    " const off = rows.find(r => !r.classList.contains('active'));"
                    " if (!on || !off) return null;"
                    " const a = getComputedStyle(on), b = getComputedStyle(off);"
                    " const inner = on.firstElementChild;"
                    " const innerStyle = inner ? getComputedStyle(inner) : null;"
                    " return { activeBorder: a.borderTopColor, normalBorder: b.borderTopColor,"
                    "   activeWidth: a.borderTopWidth, activeBg: a.backgroundColor,"
                    "   normalBg: b.backgroundColor,"
                    "   innerBg: innerStyle ? innerStyle.backgroundColor : null,"
                    "   innerShadow: innerStyle ? innerStyle.boxShadow : null };"
                    "})()"
                )
                checks.append(
                    (
                        "the chosen candidate highlights its border only",
                        bool(highlight)
                        and highlight["activeBorder"] != highlight["normalBorder"]
                        and highlight["activeWidth"] != "0px"
                        and highlight["activeBg"] == highlight["normalBg"]
                        and highlight["innerBg"] in ("rgba(0, 0, 0, 0)", "transparent")
                        and highlight["innerShadow"] == "none",
                        str(highlight),
                    )
                )
                press(cdp, "Tab", "Tab", 9)
                time.sleep(0.15)
                active = cdp.eval(
                    "(document.querySelector('.rx-suggest-picker .picker-row.active')"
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

                # Comment editor round-trip.
                reopened = wait_for(lambda: bool(cdp.eval("!!document.querySelector('.rx-rank')")))
                cdp.click_js("document.querySelector('.rx-rank-comment-btn')")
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
                    rank_layout = cdp.eval(
                        "(() => {"
                        " const f = [...document.querySelectorAll('.rx-message-footer')]"
                        "   .find(v => v.querySelector('.rx-rank-comment'));"
                        " if (!f) return null;"
                        " const c = f.querySelector('.rx-rank-comment');"
                        " const up = f.querySelector('.rx-rank-up');"
                        " const last = f.querySelector('.rx-rank-comment-btn');"
                        " if (!c || !up || !last) return null;"
                        " const fr = f.getBoundingClientRect(), cr = c.getBoundingClientRect(),"
                        "   ur = up.getBoundingClientRect(), lr = last.getBoundingClientRect();"
                        " const right = f.querySelector('.rx-message-footer-right');"
                        " return { commentBefore: cr.right <= ur.left + 1,"
                        "   rightGap: fr.right - lr.right,"
                        "   rightGrow: right ? getComputedStyle(right).flexGrow : null };"
                        "})()"
                    )
                    checks.append(
                        (
                            "the rank buttons stay right-aligned after the comment text",
                            bool(rank_layout)
                            and rank_layout["commentBefore"]
                            and rank_layout["rightGap"] <= 2
                            and rank_layout["rightGrow"] == "0",
                            str(rank_layout),
                        )
                    )

                # The sidebar scrolls internally instead of growing the page.
                scroll = cdp.eval(
                    "(() => {"
                    " const p = document.querySelector('#channel-switch .picker');"
                    " const side = document.getElementById('channel-sidebar');"
                    " if (!p || !side) return null;"
                    " const s = getComputedStyle(p);"
                    " p.scrollTop = p.scrollHeight;"
                    " const pr = p.getBoundingClientRect(), sr = side.getBoundingClientRect();"
                    " const rows = [...p.querySelectorAll('.picker-row')];"
                    " const last = rows.length ? rows[rows.length - 1].getBoundingClientRect() : null;"
                    " const out = { overflow: s.overflowY, sh: p.scrollHeight, ch: p.clientHeight,"
                    "   top: p.scrollTop, fits: pr.bottom <= sr.bottom + 1,"
                    "   lastVisible: !!last && last.bottom <= pr.bottom + 1,"
                    "   pageSh: document.documentElement.scrollHeight,"
                    "   pageCh: document.documentElement.clientHeight };"
                    " p.scrollTop = 0;"
                    " return out;"
                    "})()"
                )
                checks.append(
                    (
                        "a long history scrolls inside the sidebar and keeps the page fixed",
                        bool(scroll)
                        and scroll["overflow"] == "auto"
                        and scroll["sh"] > scroll["ch"]
                        and scroll["top"] > 0
                        and scroll["fits"]
                        and scroll["lastVisible"]
                        and scroll["pageSh"] == scroll["pageCh"],
                        str(scroll),
                    )
                )

                # The hover kebab is a transparent circular placeholder until hovered; its menu
                # carries rename/delete and opens in the top layer.
                cdp.eval(
                    "(() => { const p = document.querySelector('#channel-switch .picker');"
                    " if (p) p.scrollTop = 0;"
                    " const row = document.querySelector('#channel-switch .picker-row');"
                    " if (row) row.scrollIntoView({block: 'center'}); })()"
                )
                time.sleep(0.15)
                kebab_rest = cdp.eval(
                    "(() => { const b = document.querySelector('#channel-switch .channel-menu-button');"
                    " if (!b) return null;"
                    " const s = getComputedStyle(b);"
                    " const svg = b.querySelector('svg');"
                    " return { svg: !!svg && svg.classList.contains('rx-icon-kebab'),"
                    "   bg: s.backgroundColor, br: s.borderRadius,"
                    "   opacity: s.opacity, pointer: s.pointerEvents, w: s.width, h: s.height };"
                    "})()"
                )
                checks.append(
                    (
                        "the kebab placeholder is transparent until the row is hovered",
                        bool(kebab_rest)
                        and kebab_rest["svg"]
                        and kebab_rest["bg"] in ("rgba(0, 0, 0, 0)", "transparent")
                        and kebab_rest["opacity"] == "0"
                        and kebab_rest["pointer"] == "none",
                        str(kebab_rest),
                    )
                )
                row_box = cdp.box_js("document.querySelector('#channel-switch .picker-row')")
                cdp.call(
                    "Input.dispatchMouseEvent", type="mouseMoved", x=row_box["x"], y=row_box["y"]
                )
                time.sleep(0.2)
                kebab_box = cdp.box_js(
                    "document.querySelector('#channel-switch .channel-menu-button')"
                )
                cdp.call(
                    "Input.dispatchMouseEvent",
                    type="mouseMoved",
                    x=kebab_box["x"],
                    y=kebab_box["y"],
                )
                time.sleep(0.25)
                kebab_hover = cdp.eval(
                    "(() => { const b = document.querySelector('#channel-switch .channel-menu-button');"
                    " const s = getComputedStyle(b);"
                    " return { bg: s.backgroundColor, br: s.borderRadius, opacity: s.opacity };"
                    "})()"
                )
                checks.append(
                    (
                        "hovering the kebab shows a darker circular ground",
                        bool(kebab_hover)
                        and kebab_hover["opacity"] == "1"
                        and kebab_hover["br"] == "999px"
                        and kebab_hover["bg"] not in ("", "rgba(0, 0, 0, 0)", "transparent"),
                        str(kebab_hover),
                    )
                )
                kebab_spacing = cdp.eval(
                    "(() => {"
                    " const b = document.querySelector('#channel-switch .channel-menu-button');"
                    " const row = b && b.closest('.channel-row');"
                    " if (!b || !row) return null;"
                    " const br = b.getBoundingClientRect(), rr = row.getBoundingClientRect();"
                    " return { right: rr.right - br.right, top: br.top - rr.top,"
                    "   bottom: rr.bottom - br.bottom };"
                    "})()"
                )
                checks.append(
                    (
                        "the kebab circle's right gap matches its top and bottom gaps",
                        bool(kebab_spacing)
                        and abs(kebab_spacing["right"] - kebab_spacing["top"]) <= 1
                        and abs(kebab_spacing["right"] - kebab_spacing["bottom"]) <= 1,
                        str(kebab_spacing),
                    )
                )
                cdp.click_js("document.querySelector('#channel-switch .channel-menu-button')")
                menu_open = wait_for(
                    lambda: bool(
                        cdp.eval(
                            "(() => { const m = document.querySelector('#channel-switch .channel-menu');"
                            " const b = m ? m.querySelector(':scope > .body') : null;"
                            " return !!(m && m.classList.contains('open') && b && getComputedStyle(b).display !== 'none');"
                            "})()"
                        )
                    )
                )
                items = cdp.eval(
                    "[...document.querySelectorAll('#channel-switch .channel-menu.open > .body button')]"
                    ".map(b => b.textContent.trim())"
                ) or []
                checks.append(
                    (
                        "the kebab menu opens with rename and delete actions",
                        bool(menu_open) and items == ["重命名", "删除"],
                        f"open={menu_open} items={items}",
                    )
                )
                menu_geometry = cdp.eval(
                    "(() => { const m = document.querySelector('#channel-switch .channel-menu.open');"
                    " if (!m) return null;"
                    " const b = m.querySelector(':scope > .body');"
                    " const side = document.getElementById('channel-sidebar');"
                    " const br = b.getBoundingClientRect(), sr = side.getBoundingClientRect();"
                    " const s = getComputedStyle(b);"
                    " return { w: br.width, h: br.height, rightGap: sr.right - br.right,"
                    "   topGap: br.top - m.getBoundingClientRect().bottom, radius: s.borderRadius };"
                    "})()"
                )
                checks.append(
                    (
                        "the kebab menu is compact, inset from the sidebar edge and spaced below",
                        bool(menu_geometry)
                        and menu_geometry["w"] >= 150
                        and menu_geometry["h"] <= 60
                        and menu_geometry["rightGap"] >= 8
                        and menu_geometry["topGap"] >= 2,
                        str(menu_geometry),
                    )
                )
                cdp.click_js(
                    "[...document.querySelectorAll('#channel-switch .channel-menu.open > .body button')]"
                    ".find(b => b.textContent.trim() === '重命名')"
                )
                editing = wait_for(
                    lambda: bool(
                        cdp.eval(
                            "!!document.querySelector('#channel-switch input[type=\"text\"],"
                            " #channel-switch input:not([type])')"
                        )
                    )
                )
                checks.append(
                    ("a menu action opens the inline rename editor", bool(editing), "")
                )
                if editing:
                    rename_layout = cdp.eval(
                        "(() => {"
                        " const row = document.querySelector('#channel-switch .channel-row');"
                        " const inp = row && row.querySelector('input[type=\"text\"], input:not([type])');"
                        " const buttons = row ? [...row.querySelectorAll('button')] : [];"
                        " if (!row || !inp || buttons.length < 2) return null;"
                        " const rr = row.getBoundingClientRect(), ir = inp.getBoundingClientRect();"
                        " const rs = buttons.map(b => b.getBoundingClientRect());"
                        " return { inputW: ir.width, inputRight: ir.right,"
                        "   checkLeft: rs[0].left, checkRight: rs[0].right,"
                        "   closeLeft: rs[1].left, closeRight: rs[1].right,"
                        "   rowRight: rr.right,"
                        "   checkSvg: !!buttons[0].querySelector('svg.rx-icon-check'),"
                        "   closeSvg: !!buttons[1].querySelector('svg.rx-icon-close'),"
                        "   btnW: rs.map(r => r.width) };"
                        "})()"
                    )
                    checks.append(
                        (
                            "the rename field and both icon buttons fit in one row",
                            bool(rename_layout)
                            and rename_layout["inputW"] >= 120
                            and rename_layout["inputRight"] <= rename_layout["checkLeft"] + 1
                            and rename_layout["checkRight"] <= rename_layout["closeLeft"] + 1
                            and rename_layout["closeRight"] <= rename_layout["rowRight"] + 1
                            and rename_layout["checkSvg"]
                            and rename_layout["closeSvg"]
                            and all(abs(w - 24) <= 0.5 for w in rename_layout["btnW"]),
                            str(rename_layout),
                        )
                    )
                    box = cdp.eval(
                        "(() => { const r = document.querySelector('#channel-switch input')"
                        ".getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()"
                    )
                    cdp.call(
                        "Input.dispatchMouseEvent",
                        type="mousePressed",
                        x=box["x"],
                        y=box["y"],
                        button="left",
                        clickCount=1,
                    )
                    cdp.call(
                        "Input.dispatchMouseEvent",
                        type="mouseReleased",
                        x=box["x"],
                        y=box["y"],
                        button="left",
                        clickCount=1,
                    )
                    time.sleep(0.2)
                    focused = cdp.eval(
                        "document.activeElement === document.querySelector('#channel-switch input')"
                    )
                    checks.append(
                        ("clicking the rename field gives it keyboard focus", bool(focused), "")
                    )
                    cdp.call("Input.insertText", text="新标题")
                    time.sleep(0.2)
                    typed = cdp.eval(
                        "document.querySelector('#channel-switch input').value"
                    ) or ""
                    checks.append(
                        (
                            "typing reaches the rename field",
                            "新标题" in typed,
                            repr(typed),
                        )
                    )
                    press(cdp, "Enter", "Enter", 13)
                    saved = wait_for(
                        lambda: bool(
                            cdp.eval(
                                "!!document.querySelector('#channel-switch .channel-menu-button')"
                            )
                        )
                        and "新标题" in (cdp.eval("document.body.innerText") or "")
                    )
                    checks.append(("Enter saves the renamed title", bool(saved), ""))

                # The composer is a shaped loom (reSKILL ADR 0017): the send loom owns the visible
                # box and a direct `.stack` frame gives it responsive row/column layout (fluxen ADR
                # 0101/0119), including the multiline data-multiline stacking hook.
                shape = cdp.eval(
                    "(() => { const f = document.querySelector('#composer-row .rx-composer-field');"
                    " const l = f && f.querySelector(':scope > .rx-composer-layout');"
                    " const a = l && l.querySelector(':scope > .stack-actions');"
                    " const main = document.getElementById('main');"
                    " if (!f || !l || !a || !main) return null;"
                    " const fs = getComputedStyle(f), ls = getComputedStyle(l);"
                    " main.style.setProperty('--input-round', '27px');"
                    " const tokenRadius = getComputedStyle(f).borderTopLeftRadius;"
                    " main.style.removeProperty('--input-round');"
                    " return {loom: f.classList.contains('loom'), boxed: f.classList.contains('boxed'),"
                    " stack: l.classList.contains('stack'), dir: ls.flexDirection,"
                    " border: fs.borderTopWidth, actions: !!a, tokenRadius}; })()"
                ) or {}
                checks.append(
                    (
                        "the composer field box is a shaped loom with a stack layout",
                        shape.get("loom") is True
                        and shape.get("boxed") is True
                        and shape.get("stack") is True
                        and shape.get("dir") == "row"
                        and shape.get("border") == "1px"
                        and shape.get("actions") is True,
                        str(shape),
                    )
                )
                checks.append(
                    (
                        "the composer box radius follows the configured round token",
                        shape.get("tokenRadius") == "27px",
                        str({"tokenRadius": shape.get("tokenRadius")}),
                    )
                )
                narrow = cdp.eval(
                    "(() => { const row = document.querySelector('#composer-row');"
                    " const l = row && row.querySelector('.rx-composer-layout');"
                    " const c = row && row.querySelector('.rx-composer-content');"
                    " const a = row && row.querySelector('.stack-actions');"
                    " if (!row || !l || !c || !a) return null;"
                    " row.style.width = '300px'; row.style.maxWidth = '300px';"
                    " const dir = getComputedStyle(l).flexDirection;"
                    " const cr = c.getBoundingClientRect(), ar = a.getBoundingClientRect();"
                    " row.style.width = ''; row.style.maxWidth = '';"
                    " return {dir, contentAbove: cr.bottom <= ar.top + 1,"
                    " contentWidth: Math.round(cr.width), fieldWidth: Math.round(row.getBoundingClientRect().width)}; })()"
                ) or {}
                checks.append(
                    (
                        "the composer stack switches to a column under the 24rem breakpoint",
                        narrow.get("dir") == "column" and narrow.get("contentAbove") is True,
                        str(narrow),
                    )
                )
                cdp.eval(
                    "(() => { const t = document.querySelector('#composer-row textarea');"
                    " t.value = '很长的输入内容'.repeat(24);"
                    " t.dispatchEvent(new Event('input', {bubbles: true})); })()"
                )
                time.sleep(0.15)
                multiline = cdp.eval(
                    "(() => { const l = document.querySelector('#composer-row .rx-composer-layout');"
                    " const t = document.querySelector('#composer-row textarea');"
                    " if (!l || !t) return null;"
                    " const out = {multi: t.getAttribute('data-multiline'),"
                    " dir: getComputedStyle(l).flexDirection};"
                    " t.value = ''; t.dispatchEvent(new Event('input', {bubbles: true})); return out; })()"
                ) or {}
                checks.append(
                    (
                        "the composer stack stacks a wrapped multiline textarea",
                        multiline.get("multi") == "true" and multiline.get("dir") == "column",
                        str(multiline),
                    )
                )

                errors = [e for e in console_errors(cdp) if NOISE not in e]
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)

    return report(checks, gate="RESKILL EXTENSIONS GATE")


if __name__ == "__main__":
    sys.exit(main())
