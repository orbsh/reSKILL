"""Per-app activity feed for the navigation centre strip (ADR 0013).

Extensions publish small current-state items by stable key; the layout reads a per-owner signal
and renders the strip and its hover detail. The feed is memory only: job/executor stores stay the
durable sources. Items are owner-filtered per connection (`owner_id=None` is deployment-global).
"""

from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from reflux.signals import Signal

__all__ = [
    "ActivityAPI",
    "ActivityFeed",
    "ActivityItem",
    "MAX_STRIP_ITEMS",
    "feed",
    "reset",
]

MAX_STRIP_ITEMS = 8


@dataclass(frozen=True)
class ActivityItem:
    """One current activity indicator.

    `detail` is a node or a zero/one-argument callable returning nodes/string; it must be cheap
    because it is rebuilt whenever the feed changes. Full data lives on the dedicated page.
    """

    key: str
    kind: str
    owner_id: str | None = None
    glyph: str | None = None
    preset: str | None = None
    active: bool = False
    detail: Any = None
    href: str | None = None
    order: float = 0.0


class ActivityFeed:
    """Current-state items plus one per-connection Signal, connected by the layout draw."""

    def __init__(self, *, limit: int = MAX_STRIP_ITEMS) -> None:
        self._limit = max(1, int(limit))
        self._lock = threading.RLock()
        self._items: dict[str, ActivityItem] = {}
        self._versions: dict[str, int] = {}
        self._revision = 0
        self._devices: list[weakref.ReferenceType] = []

    def set(self, item: ActivityItem) -> None:
        if not isinstance(item, ActivityItem):
            raise TypeError("activity.set expects an ActivityItem")
        if not str(item.key or "").strip():
            raise ValueError("activity item needs a non-empty key")
        key = str(item.key)
        with self._lock:
            self._items[key] = item
            self._versions[key] = self._versions.get(key, 0) + 1
            self._revision += 1
        self._broadcast()

    def remove(self, key: str) -> None:
        key = str(key)
        with self._lock:
            if key not in self._items:
                return
            del self._items[key]
            self._versions.pop(key, None)
            self._revision += 1
        self._broadcast()

    def snapshot(self, owner_id: str | None = None) -> list[ActivityItem]:
        with self._lock:
            return self._visible(owner_id)

    def connect(self, device: Any) -> Signal:
        """Return this connection's Signal, creating it in `device.data`, and watch the device weakly."""
        with self._lock:
            signal = device.data.get("__activity_signal__")
            if not isinstance(signal, Signal):
                signal = Signal(self._rows_for(_owner_of(device)))
                device.data["__activity_signal__"] = signal
            if not any(ref() is device for ref in self._devices):
                self._devices.append(weakref.ref(device))
            return signal

    def rows_for(self, owner_id: str | None = None) -> list[tuple[str, ActivityItem]]:
        owner_key = owner_id if isinstance(owner_id, str) and owner_id else None
        with self._lock:
            return self._rows_for(owner_key)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._versions.clear()
            self._revision += 1
        self._broadcast()

    def _visible(self, owner_id: str | None) -> list[ActivityItem]:
        owner_key = owner_id if isinstance(owner_id, str) and owner_id else None
        items = [
            item
            for item in self._items.values()
            if item.owner_id is None or (owner_key is not None and item.owner_id == owner_key)
        ]
        items.sort(key=lambda item: (item.order, item.key))
        return items

    def _broadcast(self) -> None:
        with self._lock:
            live: list[weakref.ReferenceType] = []
            updates: list[tuple[Signal, list[tuple[str, ActivityItem]]]] = []
            for ref in self._devices:
                device = ref()
                if device is None:
                    continue
                live.append(ref)
                signal = device.data.get("__activity_signal__")
                if isinstance(signal, Signal):
                    updates.append((signal, self._rows_for(_owner_of(device))))
            self._devices = live
        for signal, rows in updates:
            signal.value = rows

    def _rows_for(self, owner_key: str | None) -> list[tuple[str, ActivityItem]]:
        visible = self._visible(owner_key)
        rows: list[tuple[str, ActivityItem]] = []
        shown = visible
        overflow: list[ActivityItem] = []
        if len(visible) > self._limit:
            keep = max(0, self._limit - 1)
            shown = visible[:keep]
            overflow = visible[keep:]
        for item in shown:
            version = self._versions.get(item.key, 0)
            rows.append((f"activity-{self._safe_id(item.key)}-{version}", item))
        if overflow:
            titles = "、".join(item.key for item in overflow)
            summary = ActivityItem(
                key="__more__",
                kind="overflow",
                owner_id=owner_key,
                glyph=f"+{len(overflow)}",
                detail=f"另有 {len(overflow)} 项活动：{titles}",
                order=float("inf"),
            )
            rows.append((f"activity-more-{self._revision}", summary))
        return rows

    @staticmethod
    def _safe_id(key: str) -> str:
        # Node ids are identity only; collapse separators so the row id stays readable.
        return "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in key)[:80] or "item"


_TABLE: weakref.WeakKeyDictionary[Any, ActivityFeed] = weakref.WeakKeyDictionary()


def _owner_of(device: Any) -> str | None:
    user = device.data.get("user")
    return user if isinstance(user, str) and user else None


def feed(app: Any) -> ActivityFeed:
    table = _TABLE.get(app)
    if table is None:
        table = ActivityFeed()
        _TABLE[app] = table
    return table


def reset(app: Any) -> None:
    _TABLE.pop(app, None)


class ActivityAPI:
    """The extension-facing facade: `api.activity.set(item)` / `.remove(key)`."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def set(self, item: ActivityItem) -> None:
        feed(self._app).set(item)

    def remove(self, key: str) -> None:
        feed(self._app).remove(key)
