"""Layout-owned activity strip in the header centre (ADR 0013).

The strip is a keyed `tiles` list in the `status` zone plus a detail panel that is a sibling of
the strip (never nested inside a clipping list). CSS reveals the panel while a row is hovered or
contains focus; both rows and details are driven by the same per-owner feed signal so updates with
the panel hidden are already in place when it is shown again.
"""

from __future__ import annotations

import inspect
from typing import Any

from reflux import signals
from reflux.sdk import h
from reflux.sdk.types import Accrete

from reskill.ext.activity import ActivityItem
from reskill.ext.activity import feed as activity_feed
from reskill.id_color import id_color

__all__ = ["build_detail", "activity_region"]

_GLYPH_DEFAULT = "●"


def build_detail(item: ActivityItem, ctx: Any = None) -> Accrete:
    """Evaluate an item's detail builder and return a node to place in the panel or a card."""
    value = item.detail
    if callable(value):
        try:
            params = [
                parameter
                for parameter in inspect.signature(value).parameters.values()
                if parameter.kind
                in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
            ]
            value = value(ctx) if params else value()
        except (TypeError, ValueError):
            value = value(ctx)
    if value is None:
        return h.text("", classes=["rx-activity-detail-text"])
    if isinstance(value, str):
        return h.text(value, classes=["rx-activity-detail-text"])
    if isinstance(value, (list, tuple)):
        return h.frame(
            *(build_detail(ActivityItem(key=item.key, kind=item.kind, detail=part)) for part in value),
            classes=["rx-activity-detail-content"],
        )
    return value


def _row(ctx: Any, item: ActivityItem, row_id: str) -> Accrete:
    glyph = item.glyph if isinstance(item.glyph, str) and item.glyph else _GLYPH_DEFAULT
    classes = ["rx-activity-item", id_color(item.key)]
    if item.active:
        classes.append("rx-activity-active")
    glyph_node = (
        h.glyph(preset=item.preset, size="16px", classes=["rx-activity-glyph"])
        if isinstance(item.preset, str) and item.preset
        else h.text(glyph, classes=["rx-activity-glyph"])
    )
    return h.frame(
        h.link(
            children=[glyph_node],
            href=item.href or "#",
            classes=["rx-activity-link"],
        ),
        classes=classes,
        id=row_id,
    )


def _panel(ctx: Any, rows: list[tuple[str, ActivityItem]]) -> Accrete:
    details: list[Accrete] = []
    for _row_id, item in rows:
        details.append(
            h.frame(
                build_detail(item, ctx),
                classes=["rx-activity-detail-item", id_color(item.key)],
            )
        )
    return h.frame(*details, classes=["rx-activity-details"])


def activity_region(scope: Any, props: dict[str, Any] | None = None) -> Accrete:
    """The layout's `status` region contribution: keyed strip rows and one overlay panel."""
    ctx = scope.ctx
    rows = activity_feed(ctx.app).connect(ctx.device)
    signals.keyed(rows, scope / "items", lambda item, row_id: _row(ctx, item, row_id))
    signals.Computed(lambda: _panel(ctx, rows.value)).bind(scope / "details")
    return h.frame(
        h.tiles(
            dir="row",
            classes=["rx-activity-strip"],
            id="activity-strip",
            slot={'value': scope / "items"},
        ),
        h.frame(
            classes=["rx-activity-panel"],
            id="activity-panel",
            slot={'value': scope / "details"},
        ),
        classes=["rx-activity-root"],
        id="layout-activity",
    )
