"""A minimal reSKILL extension: one page and one island.

It is deliberately not in `extensions/`; copy or symlink this directory there, add `hello` to
`extensions.enabled`, and open `/hello`. The island owns the input's state, so the example shows the
host API rather than a page-level global.
"""

from __future__ import annotations

from reflux import signals
from reflux.sdk import h


def register(api) -> None:
    @api.island()
    def greeting(ctx, scope, props):
        name = signals.Signal("").bind(scope / "name")

        def submit(value):
            name.value = str(value.get("name") or "")

        return h.frame(
            h.text("Hello", variant="heading-1"),
            h.loom(
                h.input(tag="name", placeholder="Your name", id="hello-name"),
                h.button("Greet"),
                sink=submit,
                submit=["enter", "button"],
                id="hello-form",
            ),
            h.text(source=name.view(lambda value: h.text(str(value))), id="hello-output"),
            variant="card",
            id="hello-island",
        )

    @api.page("/hello", title="Hello")
    def page(ctx, match):
        return h.frame(
            h.text("A reSKILL extension", variant="muted"),
            h.island(greeting, key="greeting", props={"source": "examples/demo/extensions/hello"}),
            id="hello-page",
        )
