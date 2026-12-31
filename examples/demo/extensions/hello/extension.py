"""A minimal reSKILL extension: one page and one island.

It is deliberately not in `extensions/`; copy or symlink this directory there, add `hello` to
`extensions.enabled`, and open `/hello`. The island owns the input's state, so the example shows the
host API rather than a page-level global.
"""

from __future__ import annotations

from reflux.sdk import h


def register(api) -> None:
    @api.island()
    def greeting(scope, props):
        name = scope.signal("name", "")

        def submit(value):
            name.value = str(value.get("name") or "")

        return h.frame(
            h.text("Hello", variant="heading-1"),
            h.loom(
                h.input(tag="name", id="hello-name", slot={'placeholder': "Your name"}),
                h.button("Greet"),
                submit=["enter", "button"],
                id="hello-form",
                dest={'value': submit},
            ),
            h.text(id="hello-output", slot={'value': name.view(lambda value: h.text(str(value)))}),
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
