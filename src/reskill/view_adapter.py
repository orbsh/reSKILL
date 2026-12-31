"""Declarative form views for subprocess skills.

A classic/CGI skill cannot hold a reflux island or call `ctx.wait_ui`; it returns a plain
description instead:

    {"view": {"kind": "form", "id": "shipping", "title": "寄件",
              "fields": [{"name": "receiver", "label": "收件人"}],
              "submit": {"argv": ["save-shipping"]}}}

The adapter validates that shape (no arbitrary sinks/URLs), generates the island key, renders the
form through the same field builders Python skills use, and binds submit to execute the skill
again with the declared argv and the submitted values. The skill result itself is not sent to the
LLM once its view is handled.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from reflux.sdk import h

from .skill_runtime import _field_node, _normalise_fields, _submitted

__all__ = [
    "DeclarativeView",
    "extract_view",
    "render_view",
    "strip_view",
    "validate_view",
]

_ALLOWED_KEYS = {"kind", "id", "title", "fields", "submit"}
_FORBIDDEN_KEYS = {"sink", "url", "urls", "callback_url", "callback_function", "callback_ws", "action"}


def _reject_forbidden(value: Any, where: str = "view") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _FORBIDDEN_KEYS:
                raise ValueError(f"{where}.{key} is not allowed; the adapter owns submission")
            _reject_forbidden(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_forbidden(item, f"{where}[{index}]")


class DeclarativeView:
    """One validated form view ready to render or reject."""

    def __init__(self, view_id: str, title: str, fields: list[dict[str, Any]], submit_label: str, argv: list[str]):
        self.id = view_id
        self.title = title
        self.fields = fields
        self.submit_label = submit_label
        self.argv = argv


def validate_view(raw: Any) -> DeclarativeView:
    """Validate the `view` dict; unknown kinds/keys and arbitrary sinks are rejected."""
    if not isinstance(raw, dict):
        raise ValueError("view must be an object")
    _reject_forbidden(raw)
    unknown = sorted(set(raw) - _ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"view has unknown keys: {', '.join(unknown)}")
    kind = raw.get("kind")
    if kind != "form":
        raise ValueError(f"unsupported view kind: {kind!r}; the adapter knows form")
    view_id = str(raw.get("id") or "form").strip() or "form"
    title = str(raw.get("title") or "").strip()
    fields = _normalise_fields(raw.get("fields") or [])
    if not fields:
        raise ValueError("view form needs at least one field")
    submit = raw.get("submit")
    if not isinstance(submit, dict):
        raise ValueError("view form needs a submit object")
    _reject_forbidden(submit, "view.submit")
    allowed_submit = {"argv", "label"}
    bad = sorted(set(submit) - allowed_submit)
    if bad:
        raise ValueError(f"view.submit has unknown keys: {', '.join(bad)}")
    argv_raw = submit.get("argv") or []
    if not isinstance(argv_raw, (list, tuple)) or not all(isinstance(item, str) for item in argv_raw):
        raise ValueError("view.submit.argv must be a list of strings")
    label = str(submit.get("label") or "提交")
    return DeclarativeView(view_id, title, fields, label, [str(item) for item in argv_raw])


def extract_view(result: Any) -> Any | None:
    """Find a `view` in a skill result envelope (or directly in its data object)."""
    if not isinstance(result, dict):
        return None
    if "view" in result:
        return result["view"]
    data = result.get("data")
    if isinstance(data, dict) and "view" in data:
        return data["view"]
    return None


def strip_view(result: dict[str, Any]) -> dict[str, Any]:
    """Remove the view description from what goes back to the LLM."""
    out = dict(result)
    out.pop("view", None)
    data = out.get("data")
    if isinstance(data, dict) and "view" in data:
        remaining = dict(data)
        remaining.pop("view", None)
        out["data"] = remaining if remaining else None
    return out


def render_view(
    runtime: Any,
    raw: Any,
    *,
    skill: str,
    execute: Any,
) -> Any:
    """Validate `raw`, append the form island to the current turn, return the node.

    `execute(values) -> awaitable[dict]` runs the skill again after submission; the adapter never
    accepts a sink or callback address from the skill.
    """
    view = validate_view(raw)
    call_id = uuid4().hex
    turn = getattr(runtime, "turn_id", None) or "turn"
    island_key = f"skill:{skill}:{turn}:{view.id}:{call_id}"

    def form(scope: Any, props: dict[str, Any]) -> Any:
        note = scope.signal("note", h.text(""))

        async def submit(value: Any) -> None:
            values = _submitted(value)
            note.value = h.text("提交中…", variant="muted")
            try:
                result = await execute(values)
            except Exception as exc:  # noqa: BLE001 - submit errors belong in the form
                note.value = h.text(f"提交失败：{exc}", variant="danger")
                return
            error = ""
            if isinstance(result, dict):
                error = str(result.get("error") or "")
                if not error and isinstance(result.get("data"), dict):
                    error = str(result["data"].get("error") or "")
            if error:
                note.value = h.text(error, variant="danger")
            else:
                note.value = h.text("已提交", variant="muted")

        children: list[Any] = []
        if view.title:
            children.append(h.text(view.title, variant="heading-3"))
        inputs: list[Any] = []
        for field in view.fields:
            children.append(h.text(field["label"], variant="muted"))
            inputs.append(_field_node(field, call_id))
        children.append(
            h.loom(
                *inputs,
                h.button(view.submit_label),
                submit=["enter", "button"],
                id=f"view-{call_id}-submit",
                dest={'value': submit},
            )
        )
        children.append(h.text(id=f"view-{call_id}-note", slot={'value': note}))
        return h.frame(*children, id=f"view-{call_id}", variant="card")

    form.__reflux_island__ = "skill_view_form"  # type: ignore[attr-defined]
    form.__reskill_island__ = "skill_view_form"  # type: ignore[attr-defined]
    node = runtime.ctx.island(form, key=island_key, props={})
    runtime.views.append(node)
    return node


def handle_result_view(
    result: Any,
    *,
    runtime: Any,
    skill: str,
    execute: Any,
) -> dict[str, Any] | None:
    """Render a view found in `result` and strip it; None when there is no view."""
    raw = extract_view(result)
    if raw is None:
        return None
    if runtime is None:
        raise ValueError(
            "this skill returned a view but there is no chat runtime to render it; "
            "views are only available inside a chat turn"
        )
    render_view(runtime, raw, skill=skill, execute=execute)
    return strip_view(result) if isinstance(result, dict) else None


def json_error(error: Exception) -> str:
    return json.dumps({"error": f"invalid view: {error}", "code": -1}, ensure_ascii=False)
