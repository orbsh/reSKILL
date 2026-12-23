#!/usr/bin/env python3
"""Cards gate — a skill's table and chart, through the real page.

The unit tests own the data half (`tests/test_cards.py`: the envelope carries cards, history rebuilds
them). What only a browser answers is whether the nodes draw: a table is entries in a grid, and a
chart is the g2chart addon, which must load its module and paint a canvas.

    python3 tools/gate_cards.py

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
from reskill.core.context import AgentContext  # noqa: E402
from reskill.skills import (  # noqa: E402
    ClassicSkillFormat,
    PythonSkillFormat,
    SkillsProvider,
    register_skill_format,
)

# The provider asks the process-wide registry; the `skills` extension is what normally fills it.
register_skill_format(PythonSkillFormat())
register_skill_format(ClassicSkillFormat())
PROVIDER = SkillsProvider([str(REPO / "examples" / "demo" / "skills")])


class SkillModel:
    """A model whose turn is one skill call: the tool loop's part is not what this gate checks."""

    name = "skill"

    def __init__(self) -> None:
        self.runtime = None

    def bind_runtime(self, runtime) -> None:
        self.runtime = runtime

    async def reply(self, context):
        result = await PROVIDER.execute(
            skill="report",
            script="sales",
            args=[],
            params={},
            context=AgentContext(metadata={"skill_runtime": self.runtime}),
        )
        await PROVIDER.execute(
            skill="report",
            script="banner",
            args=[],
            params={},
            context=AgentContext(metadata={"skill_runtime": self.runtime}),
        )
        yield f"共 {result['data']['total']} 件"


def wait_for(predicate, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def main() -> int:
    PROVIDER.build()
    checks: list[tuple[str, bool, str]] = []
    home = os.getcwd()
    with tempfile.TemporaryDirectory() as where:
        os.chdir(where)
        try:
            chat.settings.model_factory = lambda ctx: SkillModel()
            app = build_app(auth=False)
            with open_page(app=app, path="/chat", settle=0.9) as (cdp, _base):
                drawn = wait_for(lambda: bool(cdp.eval("!!document.querySelector('textarea')")))
                checks.append(("the composer is on the page", bool(drawn), ""))

                cdp.eval(
                    "(() => {"
                    " const input = document.querySelector('textarea');"
                    " input.value = 'report';"
                    " input.dispatchEvent(new Event('input', {bubbles: true}));"
                    " return input.value;"
                    "})()"
                )
                cdp.click_js(
                    "[...document.querySelectorAll('button')].find(b => b.textContent.trim() === '发送')"
                )
                landed = wait_for(lambda: "共 285 件" in (cdp.eval("document.body.innerText") or ""))
                body = cdp.eval("document.body.innerText") or ""
                checks.append(("the skill's answer lands", bool(landed), body[-100:].replace("\n", " / ")))

                # The table is static entries; the chart paints a canvas once its module loads.
                checks.append(("the table draws its rows", "华东" in body and "120" in body, ""))
                painted = wait_for(lambda: bool(cdp.eval("document.querySelectorAll('canvas').length")))
                checks.append(("the chart paints a canvas", bool(painted), ""))
                image = wait_for(lambda: bool(cdp.eval("document.querySelectorAll('img').length")))
                checks.append(("the image card draws an img", bool(image), ""))

                noise = "<svg> attribute viewBox: Unexpected end of attribute"
                errors = [error for error in console_errors(cdp) if noise not in error]
                checks.append(("the console logged nothing of its own", not errors, f"errors={errors[:2]}"))
        finally:
            os.chdir(home)

    return report(checks, gate="RESKILL CARDS GATE")


if __name__ == "__main__":
    sys.exit(main())
