"""The query-provider point the channel logic extension depends on.

The built-in `channel` extension owns the sidebar/chat logic and declares `channel.store`. It
registers its configured SQLite/PostgreSQL store as a low-priority fallback (priority 1000); a
query extension (for example one for an existing legacy database) registers the single provider
at normal priority and replaces that fallback without copying the UI logic. Put the query
extension after `channel` in `enabled` so the subtree exists before it registers its handler.

The point uses `mode="first"` rather than `uniq` so the fallback and a query extension can coexist
and the priority decides the winner. The chosen store is resolved once at startup; requests never
dispatch through the hook.
"""

from __future__ import annotations

from reflux.points import Group, Point

__all__ = ["ChannelHook", "ChannelStorePoint"]


class ChannelStorePoint(Point):
    """`() -> ChannelStore | None` — the query extension's storage implementation."""

    mode = "first"


class ChannelHook(Group):
    """Channel extension points supplied by query extensions."""

    store: ChannelStorePoint
