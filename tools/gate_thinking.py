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

import asyncio
import os
import sys
import tempfile
import threading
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
    """A model that thinks, waits for the probe's release, calls a skill, and then answers."""

    name = "thinker"
    release = threading.Event()
    tool_release = threading.Event()

    async def reply(self, context):
        yield ReasoningContentDeltaEvent("第一行思考\n\n第二行思考\n\n")
        yield ReasoningContentDeltaEvent("最新一行思考")
        await asyncio.to_thread(self.release.wait, 5)
        tool = SimpleNamespace(tool_name="search", tool_args={"q": "rust"})
        yield ToolCallStartedEvent(tool=tool)
        await asyncio.to_thread(self.tool_release.wait, 5)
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
                landed = wait_for(lambda: "最新一行思考" in (cdp.eval("document.body.innerText") or ""))
                checks.append(("the thinking text lands", bool(landed), ""))

                live = cdp.eval(
                    "(() => {"
                    " const row = document.querySelector('.rx-message-live');"
                    " const bubble = row && row.querySelector('.rx-message-assistant');"
                    " const footer = row && row.querySelector('.rx-message-footer');"
                    " const note = footer && footer.querySelector('.rx-message-note');"
                    " const thinking = row && row.querySelector('.rx-thinking');"
                    " const icon = thinking && thinking.querySelector('.rx-thinking-icon');"
                    " const stop = footer && footer.querySelector('.rx-stop-icon');"
                    " const stopIcon = !!(stop && stop.querySelector('svg.rx-icon-stop'));"
                    " const copy = footer && footer.querySelector('.reflux-copy');"
                    " const actions = footer && footer.querySelector('.rx-message-actions');"
                    " const composerStop = [...document.querySelectorAll('#composer-row button')].some(b => b.textContent.includes('停止'));"
                    " if (!row || !bubble || !footer || !note || !icon || !stop || !copy || !actions) return null;"
                    " const fr = footer.getBoundingClientRect(), sr = stop.getBoundingClientRect(),"
                    "   nr = note.getBoundingClientRect(), cr = copy.getBoundingClientRect(), ar = actions.getBoundingClientRect(),"
                    "   br = bubble.getBoundingClientRect();"
                    " const mid = r => (r.top + r.bottom) / 2;"
                    " const sameLine = Math.abs(mid(sr) - mid(nr)) <= 2;"
                    " const flow = Math.abs(ar.left - fr.left) <= 1 && cr.left >= fr.left - 1"
                    "   && sr.left >= cr.right - 1 && nr.left >= ar.right - 1"
                    "   && nr.left - ar.right <= 12;"
                    " return {note: note.textContent, noteInBubble: !!note.closest('.rx-message-assistant'),"
                    "   stopInBubble: !!stop.closest('.rx-message-assistant'),"
                    "   stopIcon: stopIcon, stopId: stop.id,"
                    "   anim: getComputedStyle(icon.querySelector('.star1') || icon).animationName,"
                    "   play: getComputedStyle(icon.querySelector('.star1') || icon).animationPlayState, composerStop,"
                    "   sameLine, flow, footerW: fr.width, actionsW: ar.width, footerH: fr.height,"
                    "   bubbleFooterGap: fr.top - br.bottom,"
                    "   copyLeft: cr.left - fr.left, stopLeft: sr.left - fr.left,"
                    "   noteGap: nr.left - ar.right, noteRightGap: fr.right - nr.right};"
                    "})()"
                )
                checks.append(
                    (
                        "the live row flows copy, stop, then the AI note from the left",
                        bool(live)
                        and live["note"] == "本内容由AI生成"
                        and not live["noteInBubble"]
                        and not live["stopInBubble"]
                        and live["stopIcon"]
                        and live["anim"] == "glyph-pulse"
                        and live["play"] == "running"
                        and live["sameLine"]
                        and live["flow"]
                        and live["copyLeft"] < 4
                        and live["actionsW"] < 80
                        and live["noteRightGap"] > 20
                        and live["footerW"] > 0
                        and 0 <= live["bubbleFooterGap"] <= 8
                        and live["footerH"] < 40,
                        repr(live),
                    )
                )
                checks.append(
                    (
                        "the composer has no stop button",
                        bool(live) and not live["composerStop"],
                        repr(live),
                    )
                )
                Thinker.release.set()
                wait_for(lambda: bool(cdp.eval("!!document.querySelector('.rx-message-live .rx-skill-icon')")))
                gear = cdp.eval(
                    "(() => {"
                    " const row = document.querySelector('.rx-message-live');"
                    " const icon = row && row.querySelector('.rx-skill-icon');"
                    " if (!row || !icon) return null;"
                    " return {cls: icon.getAttribute('class'), anim: getComputedStyle(icon.querySelector('.spin') || icon).animationName,"
                    "   play: getComputedStyle(icon.querySelector('.spin') || icon).animationPlayState};"
                    "})()"
                )
                checks.append(
                    (
                        "the live skill gear spins on the same explicit switch",
                        bool(gear) and gear["anim"] == "glyph-spin" and gear["play"] == "running",
                        repr(gear),
                    )
                )
                Thinker.tool_release.set()
                answered = wait_for(lambda: "这是答案" in (cdp.eval("document.body.innerText") or ""))
                checks.append(("the answer lands after the stream resumes", bool(answered), ""))
                cdp.eval(
                    "(() => { window.__copied = null;"
                    " Object.defineProperty(navigator, 'clipboard', {configurable: true,"
                    " value: {writeText: (text) => { window.__copied = text; return Promise.resolve(); }}});"
                    " return true; })()"
                )
                cdp.eval(
                    "(() => { const row = [...document.querySelectorAll('.rx-message-assistant-row')]"
                    " .find(r => (r.innerText || '').includes('这是答案'));"
                    " const button = row && row.querySelector('.reflux-copy');"
                    " if (button) button.click(); return !!button; })()"
                )
                copied = wait_for(lambda: cdp.eval("window.__copied") == "这是答案")
                checks.append(
                    (
                        "the copy action copies only the answer text, not the footer",
                        bool(copied) and cdp.eval("window.__copied") == "这是答案",
                        repr(cdp.eval("window.__copied")),
                    )
                )
                after = cdp.eval(
                    "(() => {"
                    " const row = [...document.querySelectorAll('.rx-message-assistant-row')]"
                    "   .find(r => (r.innerText || '').includes('这是答案'));"
                    " const footer = row && row.querySelector('.rx-message-footer');"
                    " const note = footer && footer.querySelector('.rx-message-note');"
                    " const copy = footer && footer.querySelector('.reflux-copy');"
                    " const actions = footer && footer.querySelector('.rx-message-actions');"
                    " if (!footer || !note || !copy || !actions) return null;"
                    " const fr = footer.getBoundingClientRect(), nr = note.getBoundingClientRect(),"
                    "   cr = copy.getBoundingClientRect(), ar = actions.getBoundingClientRect();"
                    " return {noStop: !footer.querySelector('.rx-stop-icon'),"
                    "   noteGap: nr.left - ar.right, copyLeft: cr.left - fr.left,"
                    "   actionsW: ar.width, noteRightGap: fr.right - nr.right,"
                    "   actionsLeft: ar.left - fr.left, actionsRight: ar.right, noteLeft: nr.left};"
                    "})()"
                )
                checks.append(
                    (
                        "the footer flows left to right after stop disappears",
                        bool(after)
                        and after["noStop"]
                        and after["copyLeft"] < 4
                        and after["actionsLeft"] < 4
                        and after["actionsW"] < 40
                        and 0 <= after["noteGap"] <= 12
                        and after["noteRightGap"] > 20,
                        repr(after),
                    )
                )

                state_js = (
                    "(() => {"
                    " const frame = document.querySelector('.rx-thinking');"
                    " const answer = document.querySelector('#messages .text.col.markdown:not(.text-sm)');"
                    " if (!frame || !answer) return null;"
                    " const head = frame.querySelector(':scope > .frame-head');"
                    " const body = frame.querySelector(':scope > .frame-body');"
                    " const headText = head && head.querySelector('.rx-thinking-head');"
                    " const bodyText = body && body.querySelector('.rx-thinking-body');"
                    " const icon = head && head.querySelector('.rx-thinking-icon');"
                    " if (!headText || !bodyText || !icon) return null;"
                    " const hs = getComputedStyle(head); const bs = getComputedStyle(body);"
                    " const hts = getComputedStyle(headText); const acs = getComputedStyle(answer);"
                    " const hr = head.getBoundingClientRect(); const fr = frame.getBoundingClientRect();"
                    " const row = head.querySelector('.rx-probe-head'); const rr = row && row.getBoundingClientRect();"
                    " const ics = getComputedStyle(icon);"
                    " return {frameCls: frame.className, headCls: headText.className,"
                    "  bodyCls: bodyText.className, headSize: hts.fontSize, answerSize: acs.fontSize,"
                    "  headColor: hts.color, answerColor: acs.color, bodyDisplay: bs.display,"
                    "  headHeight: hr.height, headLine: parseFloat(hs.lineHeight),"
                    "  frameW: fr.width, rowW: rr ? rr.width : 0, headW: hr.width, textW: headText.getBoundingClientRect().width,"
                    "  arrow: getComputedStyle(head, '::after').content,"
                    "  glyphCls: icon.getAttribute('class'), glyphAnim: (icon.querySelector('.star1') ? getComputedStyle(icon.querySelector('.star1')).animationName : ''), glyphWidth: icon.getBoundingClientRect().width,"
                    "  headText: headText.textContent, bodyText: bodyText.textContent};"
                    "})()"
                )
                info = cdp.eval(state_js)
                checks.append(("the thinking node is a disclosure with muted small text",
                    bool(info) and "rx-thinking" in info["frameCls"]
                    and "rx-muted" in info["headCls"] and "text-sm" in info["headCls"]
                    and "rx-muted" in info["bodyCls"] and "text-sm" in info["bodyCls"], repr(info)))
                checks.append(("it draws smaller than the answer", bool(info) and info["headSize"] != info["answerSize"], repr(info)))
                checks.append(("it draws muted against the answer", bool(info) and info["headColor"] != info["answerColor"], repr(info)))
                checks.append(("collapsed shows one clipped latest line with the ring glyph and no arrow",
                    bool(info) and info["bodyDisplay"] == "none"
                    and info["headHeight"] <= info["headLine"] + 2
                    and "最新一行思考" in info["headText"]
                    and "preset-thinking" in info["glyphCls"]
                    and info["glyphWidth"] > 0
                    and info["arrow"] in ("none", "normal", "")
                    and info["frameW"] >= info["rowW"]
                    and info["frameW"] - info["rowW"] < 40, repr(info)))

                cdp.eval("(() => { const h = document.querySelector('.rx-thinking > .frame-head'); h && h.click(); return !!h; })()")
                opened = wait_for(lambda: cdp.eval(
                    "(() => { const b = document.querySelector('.rx-thinking > .frame-body');"
                    " return !!b && getComputedStyle(b).display !== 'none'; })()"
                ))
                opened_info = cdp.eval(state_js)
                checks.append(("clicking the line expands the full thinking",
                    bool(opened) and bool(opened_info)
                    and opened_info["bodyDisplay"] != "none"
                    and "第一行思考" in opened_info["bodyText"]
                    and "最新一行思考" in opened_info["bodyText"], repr(opened_info)))

                cdp.eval("(() => { const h = document.querySelector('.rx-thinking > .frame-head'); h && h.click(); return !!h; })()")
                collapsed = wait_for(lambda: cdp.eval(
                    "(() => { const b = document.querySelector('.rx-thinking > .frame-body');"
                    " return !!b && getComputedStyle(b).display === 'none'; })()"
                ))
                checks.append(("clicking again collapses it to the line", bool(collapsed), ""))

                row = cdp.eval(
                    "(() => {"
                    " const el = [...document.querySelectorAll('.text')].find(d => d.textContent.trim() === '✓ search · rust');"
                    " const answer = document.querySelector('#messages .text.col.markdown:not(.text-sm)');"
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

                time.sleep(1.25)
                stopped = cdp.eval(
                    "(() => {"
                    " const frame = document.querySelector('.rx-thinking');"
                    " const head = frame && frame.querySelector('.rx-thinking-head');"
                    " const icon = frame && frame.querySelector('.rx-thinking-icon');"
                    " if (!head || !icon) return null;"
                    " const cs = getComputedStyle(icon);"
                    " const star = icon.querySelector('.star1');"
                    " const s = star ? getComputedStyle(star) : null;"
                    " return {live: head.classList.contains('live'), anim: s ? s.animationName : 'none',"
                    "   play: s ? s.animationPlayState : 'running',"
                    "   opacity: cs.opacity, width: icon.getBoundingClientRect().width};"
                    "})()"
                )
                checks.append(("the head glyph stops after the stream and stays visible",
                    bool(stopped) and not stopped["live"] and stopped["play"] == "paused"
                    and float(stopped["opacity"]) > 0.9 and stopped["width"] > 0, repr(stopped)))

                Thinker.release.clear()
                Thinker.tool_release.clear()
                cdp.eval(
                    "(() => {"
                    " const input = document.querySelector('textarea');"
                    " input.value = 'stop me';"
                    " input.dispatchEvent(new Event('input', {bubbles: true}));"
                    " return input.value;"
                    "})()"
                )
                cdp.click_js("[...document.querySelectorAll('button')].find(b => b.textContent.trim() === '发送')")
                live_ready = wait_for(lambda: bool(cdp.eval("!!document.querySelector('.rx-message-live .rx-thinking-head')")))
                live_pos = cdp.eval(
                    "(() => {"
                    " const row = document.querySelector('.rx-message-live');"
                    " const footer = row && row.querySelector('.rx-message-footer');"
                    " const stop = footer && footer.querySelector('.rx-stop-icon');"
                    " if (!footer || !stop) return null;"
                    " const fr = footer.getBoundingClientRect(), sr = stop.getBoundingClientRect();"
                    " return {stopLeft: sr.left - fr.left};"
                    "})()"
                )
                cdp.click_js(
                    "[...document.querySelectorAll('.rx-message-live .rx-message-footer button')]"
                    ".find(b => b.querySelector('svg.rx-icon-stop'))"
                )
                wait_for(lambda: "停止中" in (cdp.eval("document.body.innerText") or ""))
                Thinker.release.set()
                Thinker.tool_release.set()
                stop_done = wait_for(lambda: bool(cdp.eval("!!document.querySelector('.rx-stop-done')")))
                stopped_row = cdp.eval(
                    "(() => {"
                    " const row = [...document.querySelectorAll('.rx-message-assistant-row')]"
                    "   .find(r => r.querySelector('.rx-stop-done'));"
                    " const bubble = row && row.querySelector('.rx-message-assistant');"
                    " const footer = row && row.querySelector('.rx-message-footer');"
                    " const stop = row && row.querySelector('.rx-stop-done');"
                    " const note = footer && footer.querySelector('.rx-message-note');"
                    " const copy = footer && footer.querySelector('.reflux-copy');"
                    " if (!row || !bubble || !footer || !stop || !note || !copy) return null;"
                    " const fr = footer.getBoundingClientRect(), sr = stop.getBoundingClientRect(),"
                    "   nr = note.getBoundingClientRect(), cr = copy.getBoundingClientRect();"
                    " return {stopIcon: !!(stop && stop.querySelector('svg.rx-icon-stop')),"
                    "   inBubble: !!stop.closest('.rx-message-assistant'),"
                    "   markerInBubble: (bubble.innerText || '').includes('⏹'),"
                    "   opacity: parseFloat(getComputedStyle(stop).opacity),"
                    "   pointer: getComputedStyle(stop).pointerEvents,"
                    "   stopLeft: sr.left - fr.left,"
                    "   order: cr.right <= sr.left + 1 && sr.right <= nr.left + 1};"
                    "})()"
                )
                checks.append(
                    (
                        "stopping keeps a disabled stop in place in the footer, not in the bubble",
                        bool(live_pos)
                        and bool(live_ready)
                        and bool(stop_done)
                        and bool(stopped_row)
                        and not stopped_row["markerInBubble"]
                        and not stopped_row["inBubble"]
                        and stopped_row["stopIcon"]
                        and stopped_row["opacity"] <= 0.5
                        and stopped_row["pointer"] == "none"
                        and stopped_row["order"]
                        and abs(stopped_row["stopLeft"] - live_pos["stopLeft"]) <= 1,
                        repr({"live": live_pos, "stopped": stopped_row}),
                    )
                )

                noise = "<svg> attribute viewBox: Unexpected end of attribute"
                errors = [error for error in console_errors(cdp) if noise not in error]
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)
    return report(checks, gate="RESKILL THINKING GATE")


if __name__ == "__main__":
    sys.exit(main())
