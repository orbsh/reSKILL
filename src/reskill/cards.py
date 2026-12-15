"""Cards: skill-drawn views worth keeping.

A card is data — `{"kind": "table", "fields": [...], "rows": [...]}` — and `card_node` builds the node
from it. History stores the data and redraws with the running build, the same rule tool rows follow:
a UI change never needs a migration.

A chart's data is the g2chart spec; the addon's host encodes it as CBOR before the module sees it, so
the card carries the plain mapping.
"""

from __future__ import annotations

from typing import Any

from reflux.sdk import h

__all__ = ["CHART_URL", "card_node", "chart_node", "form_node", "image_node", "table_node"]

CHART_URL = "/static/vendor/g2chart/index.js"


def _field(spec: Any) -> dict[str, str]:
    """One column: a plain name, or `{key, title, width, align}` from the card."""
    if isinstance(spec, str):
        return {"key": spec, "title": spec}
    key = str(spec.get("key") or spec.get("title") or "")
    field = {"key": key, "title": str(spec.get("title") or key)}
    for name in ("width", "align"):
        if spec.get(name):
            field[name] = str(spec[name])
    return field


def table_node(card: dict[str, Any], *, id: str | None = None) -> Any:
    """A `tiles` whose items are the rows and whose columns are the fields.

    `tiles` takes children as items when it has no source (`data-areas.md`), so a stored table is a
    static `tiles`: the field tracks, the header and the cell projection all still apply, and adding
    a slot later turns the same shape into a live table.
    """
    fields = [_field(spec) for spec in card.get("fields") or []]
    rows = [
        h.entry(*[h.text(str(cell), selector=field["key"]) for cell, field in zip(row, fields)])
        for row in card.get("rows") or []
    ]
    table = h.tiles(*rows, fields=fields or None, header={"selector": "hd"} if fields else None)
    title = card.get("title")
    if not title:
        if id is not None:
            table.id = id
        return table
    return h.frame(h.text(str(title)), table, grid={"gap": "4px"}, id=id)


def chart_node(card: dict[str, Any], *, id: str | None = None) -> Any:
    """The g2chart addon with the card's spec as its data."""
    return h.addon(
        url=CHART_URL,
        data=card.get("spec") or {},
        options={"height": str(card.get("height") or "260px")},
        id=id,
    )


def image_node(card: dict[str, Any], *, id: str | None = None) -> Any:
    """One image, by URL or data URI; `desc` is the alt text the renderer draws when it cannot."""
    height = str(card.get("height") or "") or None
    return h.image(
        card.get("src") or "",
        desc=str(card.get("alt") or "") or None,
        height=height,
        id=id,
    )


def form_node(card: dict[str, Any], *, id: str | None = None) -> Any:
    """A migrated old form is a read-only record: the fields it asked for, not a live control."""
    title = str(card.get("title") or "表单")
    fields = [str(field) for field in card.get("fields") or []]
    children = [h.text(title, variant="heading-3")]
    children.extend(h.text(field, variant="muted") for field in fields)
    children.append(h.text("旧表单（只读）", variant="muted"))
    return h.frame(*children, id=id, grid={"gap": "2px"})


def island_node(card: dict[str, Any], *, id: str | None = None, ctx: Any = None) -> Any | None:
    """A skill-owned island redrawn from stored data: the component is the running build's.

    The card keeps the island's name, business key and props — never the node — so a reload
    redraws the same view through the island declared by the skill. The landing namespace is
    `layout` so a page turn does not drop the island's closure sinks, the same rule the shell's
    dynamic rows follow. No delivery (a unit test building a history row offline) means no island.
    """
    if ctx is None:
        return None
    name = str(card.get("name") or "")
    component = getattr(getattr(ctx, "app", None), "islands", {}).get(name)
    if component is None:
        return None
    key = str(card.get("key") or id or f"skill-view:{name}")
    props = card.get("props") if isinstance(card.get("props"), dict) else {}
    return ctx.island(component, key=key, props=props, path="layout")


def card_node(card: dict[str, Any], *, id: str | None = None, ctx: Any = None) -> Any | None:
    """The node a card means, or `None` for a kind this build does not know."""
    kind = card.get("kind")
    if kind == "table":
        return table_node(card, id=id)
    if kind == "chart":
        return chart_node(card, id=id)
    if kind == "image":
        return image_node(card, id=id)
    if kind == "form":
        return form_node(card, id=id)
    if kind == "island":
        return island_node(card, id=id, ctx=ctx)
    return None
