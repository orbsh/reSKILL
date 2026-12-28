"""The query-provider point the rank logic extension depends on.

The built-in `rank` extension owns the footer island and declares `rank.store`. It registers its
configured SQLite store as a low-priority fallback (priority 1000); a query extension (for example
one that keeps feedback as columns on the channel message table) registers the single provider at
normal priority and replaces that fallback without copying the UI logic. Put the query extension
after `rank` in `enabled` so the point exists before it registers its handler.

The point uses `mode="first"` rather than `uniq` so the fallback and a query extension can coexist
and the priority decides the winner. The chosen store is resolved once at startup; requests never
dispatch through the hook.
"""

from __future__ import annotations

from reflux.points import Group, Point

__all__ = ["RankHook", "RankStorePoint"]


class RankStorePoint(Point):
    """`() -> RankStore | None` — the query extension's storage implementation."""

    mode = "first"


class RankHook(Group):
    """Rank extension points supplied by query extensions."""

    store: RankStorePoint
