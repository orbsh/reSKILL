"""The chat-side runtime a skill gets while it is executing.

Most skill methods only return data. A small number need to ask the user something *during* the
call: render a form, wait for the submit, and continue with the values. That is a blocking call by
construction — the tool thread is parked on a future while the reflux connection keeps serving.

The runtime is created by the chat page (it owns the delivery and the turn's view slot) and handed
to the agent context. The skill reaches it through :func:`reskill.skills.ask`, which reads the
context variable set around a Python skill method.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from typing import Any
from uuid import uuid4

from reflux.sdk import dump, h

from .cards import card_node

__all__ = ["ChatSkillRuntime", "UISubmitTimeoutError"]


class UISubmitTimeoutError(TimeoutError):
    """No user submission arrived before the wait deadline."""


FIELD_KINDS = ("text", "password", "number", "bool", "color", "picker")


def _normalise_fields(fields: Any) -> list[dict[str, Any]]:
    """Accept the small shape a skill author writes, not a second schema language.

    A field is a name (`"receiver"`) or a dict with `name`, an optional `label`, and the control it
    wants: `kind` is one of `FIELD_KINDS` (default `text`), `options` names a `picker`'s candidates,
    `labels` names a `bool` picker's two words. An unknown kind raises here rather than drawing a
    text box in its place — a form that quietly asks the wrong question is worse than one that says
    what it does not understand.
    """
    out: list[dict[str, Any]] = []
    for index, field in enumerate(fields or []):
        if isinstance(field, str):
            name = field.strip()
            label = field
            spec: dict[str, Any] = {}
        elif isinstance(field, dict):
            name = str(field.get("name") or "").strip()
            label = str(field.get("label") or name)
            spec = field
        else:
            name = ""
            label = ""
            spec = {}
        if not name:
            raise ValueError(f"field {index} needs a non-empty name")
        kind = str(spec.get("kind") or "text").strip().lower()
        if kind not in FIELD_KINDS:
            raise ValueError(
                f"field {name!r} asks for kind {kind!r}; the form knows {', '.join(FIELD_KINDS)}"
            )
        entry: dict[str, Any] = {"name": name, "label": label, "kind": kind}
        if kind == "picker":
            options = spec.get("options") or []
            if not isinstance(options, (list, tuple)) or not options:
                raise ValueError(f"field {name!r} is a picker, so it needs a non-empty `options`")
            entry["options"] = [str(option) for option in options]
        if kind == "bool":
            labels = spec.get("labels") or ["关闭", "开启"]
            if not isinstance(labels, (list, tuple)) or len(labels) != 2:
                raise ValueError(f"field {name!r} is a bool, so `labels` is two words")
            entry["labels"] = [str(word) for word in labels]
        out.append(entry)
    return out


def _field_node(field: dict[str, Any], call_id: str) -> Any:
    """The control a normalised field asks for. One control per field, all of them loom fields."""
    name = field["name"]
    node_id = f"ask-{call_id}-{name}"
    kind = field["kind"]
    if kind == "picker":
        return h.picker(tag=name, kind={"type": "text", "candidates": field["options"]}, id=node_id)
    if kind == "color":
        return h.picker(tag=name, kind={"type": "color"}, id=node_id)
    if kind == "bool":
        return h.picker(tag=name, kind={"type": "bool", "labels": field["labels"]}, id=node_id)
    return h.input(tag=name, kind=kind, id=node_id)


def _submitted(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        nested = value.get("values")
        return nested if isinstance(nested, dict) else value
    return {}


def _settle(future: asyncio.Future[dict[str, Any]], value: dict[str, Any]) -> None:
    """Complete an async wait from whichever thread the submit arrived on."""
    if not future.done():
        future.set_result(value)


def _wire(value: Any) -> Any:
    """A node tree as wire dicts; a skill may pass a built model or a mixed dict."""
    if isinstance(value, dict):
        return {key: _wire(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire(item) for item in value]
    if hasattr(value, "model_dump"):
        return dump(value)
    return value


class ChatSkillRuntime:
    """One turn's bridge from a skill method to the conversation.

    ``views`` is a slot in the assistant row. A blocking form is emitted there before the future is
    awaited, so the user sees the form while the tool thread is parked.
    """

    def __init__(self, ctx: Any, views: Any, *, timeout: float = 300.0, record: Any = None) -> None:
        self.ctx = ctx
        self.views = views
        # The turn id from the engine lets the declarative view adapter build a stable island key.
        self.turn_id: str | None = None
        # The turn's `AgentContext.metadata`, filled by the model right before the agent runs: the
        # same mapping a classic skill gets as `CONTEXT_METADATA_*` (a Python skill reads it through
        # `ctx.access_token`). Empty until a turn supplies it.
        self.metadata: dict[str, Any] = {}
        self.timeout = timeout
        # Where a card's data goes: the message's `views` envelope, so history can redraw it.
        self.record = record if record is not None else (lambda card: None)

    def send_ui(
        self,
        view: Any = None,
        *,
        key: str | None = None,
        props: dict[str, Any] | None = None,
        record: bool = True,
    ) -> Any:
        """Send one view now; the skill decides when and how many times to call this.

        `record=False` makes a named view live-only: it draws in this turn but is not written into
        the message's views envelope, so history never replays it (a form's stored props would be
        its initial, unsubmitted values).
        """
        if view is None:
            return None
        items = list(view) if isinstance(view, (list, tuple)) else [view]
        sent: list[Any] = []
        for item in items:
            if record:
                card = self._island_card(item, key=key, props=props)
                if card is not None:
                    self.record(card)
            node = self._node(item, key=key, props=props)
            self.views.append(node)
            sent.append(node)
        return sent[0] if len(sent) == 1 else sent

    def _island_card(
        self,
        view: Any,
        *,
        key: str | None = None,
        props: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """The persisted data row for an island view, or None for a raw node.

        An `@island` component or a view reference is a named view with data props; storing that
        triple lets history redraw the same island with the running build. A raw node cannot be
        serialized back into a component and is not a card.
        """
        if callable(view) and getattr(view, "__reflux_island__", None):
            name = str(getattr(view, "__reflux_island__"))
            island_key = key or f"skill-ui:{uuid4().hex}"
            return {
                "kind": "island",
                "name": name,
                "key": island_key,
                "props": props or {},
            }
        if isinstance(view, dict) and isinstance(view.get("island"), str):
            name = view["island"]
            island_key = str(view.get("key") or key or f"skill-view:{name}")
            island_props = view.get("props") if isinstance(view.get("props"), dict) else props
            return {
                "kind": "island",
                "name": name,
                "key": island_key,
                "props": island_props or {},
            }
        return None

    def show_table(self, fields: Any, rows: Any, *, title: str = "") -> Any:
        """Draw a table and keep it: the data goes into the message, the node into the turn.

        A column is a name or `{key, title, width, align}`; the width is a CSS track size and `align`
        is `start`/`center`/`end`, both passed straight to `tiles.fields`.
        """
        card = {
            "kind": "table",
            "title": str(title or ""),
            "fields": [spec if isinstance(spec, dict) else str(spec) for spec in fields or []],
            "rows": [[str(cell) for cell in row] for row in rows or []],
        }
        return self.show_card(card)

    def show_chart(self, spec: dict[str, Any], *, title: str = "", height: str = "260px") -> Any:
        """Draw a g2chart and keep it: the spec is the data (the host CBOR-encodes it for the module)."""
        return self.show_card(
            {"kind": "chart", "title": str(title or ""), "spec": dict(spec or {}), "height": str(height)}
        )

    def show_image(self, src: str, *, alt: str = "", title: str = "", height: str = "") -> Any:
        """Draw one image (URL or data URI) and keep it: `src` is the data, `alt` what it means."""
        return self.show_card(
            {
                "kind": "image",
                "title": str(title or ""),
                "src": str(src),
                "alt": str(alt),
                "height": str(height),
            }
        )

    def show_card(self, card: dict[str, Any]) -> Any:
        """Record the card, then draw it — this turn and history go through the same builder."""
        self.record(card)
        node = card_node(card)
        if node is None:
            raise ValueError(f"unknown card kind: {card.get('kind')!r}")
        self.views.append(node)
        return node

    def wait_ui(
        self,
        view: Any = None,
        *,
        fields: Any = None,
        title: str = "",
        submit: str = "提交",
        timeout: float | None = None,
        key: str | None = None,
        props: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Emit a form and park until it is submitted; return the submitted values.

        ``fields`` builds the standard form. ``view`` is for a skill-owned form node; the runtime
        replaces its sink with the waiter, so the node's submit goes straight to this future.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError(
                "wait_ui parks the calling thread; in an async skill use `await ctx.wait_ui_async(...)`"
            )
        future: Future[dict[str, Any]] = Future()

        def submitted(value: Any) -> None:
            if not future.done():
                future.set_result(_submitted(value))

        if fields is not None:
            node = self._form(fields, title=title, submit=submit, future=submitted)
        elif view is not None:
            node = self._waiting_view(view, submitted, key=key, props=props)
        else:
            raise ValueError("wait_ui needs fields= or view=")
        self.views.append(node)

        limit = self.timeout if timeout is None else timeout
        try:
            return future.result(timeout=limit)
        except TimeoutError as exc:
            label = title or "表单"
            raise UISubmitTimeoutError(
                f"用户没有操作，{label}超时（{limit:g} 秒），本次技能执行已中断"
            ) from exc

    async def wait_ui_async(
        self,
        view: Any = None,
        *,
        fields: Any = None,
        title: str = "",
        submit: str = "提交",
        timeout: float | None = None,
        key: str | None = None,
        props: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The `await` twin of `wait_ui`: an async skill waits without parking a thread.

        Same nodes, same submit path — only the wait differs, because an async skill runs on the
        event loop and `Future.result()` there would stop every other request.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()

        def submitted(value: Any) -> None:
            loop.call_soon_threadsafe(_settle, future, _submitted(value))

        if fields is not None:
            node = self._form(fields, title=title, submit=submit, future=submitted)
        elif view is not None:
            node = self._waiting_view(view, submitted, key=key, props=props)
        else:
            raise ValueError("wait_ui_async needs fields= or view=")
        self.views.append(node)

        limit = self.timeout if timeout is None else timeout
        try:
            return await asyncio.wait_for(future, timeout=limit)
        except TimeoutError as exc:
            label = title or "表单"
            raise UISubmitTimeoutError(
                f"用户没有操作，{label}超时（{limit:g} 秒），本次技能执行已中断"
            ) from exc

    def ask(
        self,
        fields: Any,
        *,
        title: str = "",
        submit: str = "提交",
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Backward-compatible convenience alias for the blocking form."""
        return self.wait_ui(
            fields=fields,
            title=title,
            submit=submit,
            timeout=timeout,
        )

    def _node(
        self,
        view: Any,
        *,
        key: str | None = None,
        props: dict[str, Any] | None = None,
    ) -> Any:
        if callable(view) and getattr(view, "__reflux_island__", None):
            island_key = key or f"skill-ui:{uuid4().hex}"
            return self.ctx.island(view, key=island_key, props=props or {})
        if isinstance(view, dict) and isinstance(view.get("island"), str):
            name = view["island"]
            component = self.ctx.app.islands.get(name)
            if component is None:
                raise KeyError(f"skill view names unknown island {name!r}")
            island_key = str(view.get("key") or key or f"skill-view:{name}")
            island_props = view.get("props") if isinstance(view.get("props"), dict) else props
            return self.ctx.island(component, key=island_key, props=island_props or {})
        return _wire(view)

    def _form(
        self,
        fields: Any,
        *,
        title: str,
        submit: str,
        future: Any,
    ) -> Any:
        normalized = _normalise_fields(fields)
        call_id = uuid4().hex

        def form(scope: Any, props: dict[str, Any]) -> Any:
            note = scope.signal("note", h.text(""))

            def done(value: Any) -> None:
                future(value)
                note.value = h.text("已提交", variant="muted")

            children = [h.text(title, variant="heading-3")] if title else []
            inputs: list[Any] = []
            for field in normalized:
                children.append(h.text(field["label"], variant="muted"))
                inputs.append(_field_node(field, call_id))
            children.append(
                h.loom(
                    *inputs,
                    h.button(submit),
                    sink=done,
                    submit=["enter", "button"],
                    id=f"ask-{call_id}-submit",
                )
            )
            children.append(h.text(source=note, id=f"ask-{call_id}-note"))
            return h.frame(*children, id=f"ask-{call_id}", variant="card")

        form.__reflux_island__ = "skill_form"  # type: ignore[attr-defined]
        form.__reskill_island__ = "skill_form"  # type: ignore[attr-defined]
        return self.ctx.island(form, key=f"skill-ask:{call_id}", props={})

    def _waiting_view(
        self,
        view: Any,
        submitted: Any,
        *,
        key: str | None,
        props: dict[str, Any] | None,
    ) -> Any:
        if callable(view) or (isinstance(view, dict) and view.get("island")):
            raise TypeError(
                "wait_ui(view=...) needs a form node with a sink; use fields= or build the form "
                "with h.frame/h.loom and pass the node"
            )
        data = _wire(view)
        bound = False

        def bind(node: Any) -> Any:
            nonlocal bound
            if isinstance(node, dict):
                if "sink" in node:
                    node["sink"] = {"__landing__": submitted, "__auth__": False}
                    bound = True
                for child in node.get("children") or []:
                    bind(child)
            elif isinstance(node, list):
                for child in node:
                    bind(child)
            return node

        data = bind(data)
        if not bound:
            raise ValueError("wait_ui view has no sink to attach the waiter to")

        def form(scope: Any, props: dict[str, Any]) -> Any:
            return data

        form.__reflux_island__ = "skill_form"  # type: ignore[attr-defined]
        form.__reskill_island__ = "skill_form"  # type: ignore[attr-defined]
        return self.ctx.island(
            form,
            key=key or f"skill-wait:{uuid4().hex}",
            props=props or {},
        )
