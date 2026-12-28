"""Deterministic id colours (ADR 0013).

A stable key hashes through the same fixed-seed 64-bit FNV-1a used by FoF's category palette into
one of a small set of Morandi-scale OKLCH slots. The returned token is a CSS class from the
product stylesheet, so the same item keeps the same colour in the strip, the hover panel and the
kanban card without an inline style.
"""

from __future__ import annotations

__all__ = ["ID_COLOR_SLOTS", "id_color", "id_color_hue"]

ID_COLOR_SLOTS = 24


def _fnv1a64(data: bytes) -> int:
    value = 14_695_981_039_346_656_037
    for byte in data:
        value ^= byte
        value = (value * 1_099_511_628_211) & 0xFFFFFFFFFFFFFFFF
    return value


def _slot(key: str) -> int:
    return _fnv1a64(str(key).encode("utf-8")) % ID_COLOR_SLOTS


def id_color(key: str) -> str:
    """The stable CSS colour token for `key` (e.g. `rx-id-7`)."""
    return f"rx-id-{_slot(key)}"


def id_color_hue(key: str) -> float:
    """The OKLCH hue in degrees represented by `id_color(key)`."""
    return _slot(key) * (360.0 / ID_COLOR_SLOTS)
