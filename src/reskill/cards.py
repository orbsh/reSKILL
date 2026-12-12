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

__all__ = ["CHART_URL", "card_node", "chart_node", "image_node", "table_node"]

CHART_URL = "/static/vendor/g2chart/index.js"


def table_node(card: dict[str, Any], *, id: str | None = None) -> Any:
    """Rows of entries in a grid. Static children — `tiles` would need a slot, and a card must survive."""
    rows: list[Any] = []
    fields = card.get("fields") or []
    if fields:
        rows.append(h.entry(*[h.text(str(field)) for field in fields]))
    for row in card.get("rows") or []:
        rows.append(h.entry(*[h.text(str(cell)) for cell in row]))
    title = card.get("title")
    children = ([h.text(str(title))] if title else []) + rows
    return h.frame(*children, grid={"gap": "4px"}, id=id)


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


def card_node(card: dict[str, Any], *, id: str | None = None) -> Any | None:
    """The node a card means, or `None` for a kind this build does not know."""
    kind = card.get("kind")
    if kind == "table":
        return table_node(card, id=id)
    if kind == "chart":
        return chart_node(card, id=id)
    if kind == "image":
        return image_node(card, id=id)
    return None
