"""Ordered vocabularies and integer masks.

A vocabulary is one process-stable order over a set of names; a mask is a Python ``int`` with one
bit per name. Sets of names are small here (skills, roles), but the algebra is generic: the module
imports nothing from ``reskill.skills`` and knows nothing about permissions. Masks are an internal
representation — they are never persisted and never cross an extension boundary, so the order only
has to be stable for the life of the process.

Two rules keep the arithmetic honest:

- every mask that enters an operation is normalized with ``& full()``; a stale mask with bits past
  the vocabulary must not leak into a complement;
- a one-hot mask tests one permission, a requirement mask tests a set. ``(a & req) == req`` means
  "has all of req"; it says nothing about a single permission spelled as a multi-bit mask.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterable

__all__ = ["Vocabulary", "mask_of", "names_of"]


class Vocabulary:
    """A stable order over names and the masks that index it."""

    __slots__ = ("_names", "_index", "_full", "_generation")

    def __init__(self, names: Iterable[str]) -> None:
        ordered = tuple(sorted({str(name) for name in names}))
        self._names = ordered
        self._index = {name: bit for bit, name in enumerate(ordered)}
        self._full = (1 << len(ordered)) - 1
        # CRC32, not hash(): the generation is a cache key and must not depend on PYTHONHASHSEED
        # when a process is restarted with the same vocabulary (a cold cache is fine; a collision
        # of two different vocabularies would be a permission bug).
        self._generation = zlib.crc32("\x00".join(ordered).encode("utf-8")) & 0xFFFFFFFF

    @property
    def generation(self) -> int:
        """Changes when the name set changes; part of every cache key that holds a mask."""
        return self._generation

    def __len__(self) -> int:
        return len(self._names)

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def index(self, name: str) -> int | None:
        return self._index.get(str(name))

    def full(self) -> int:
        return self._full

    def mask(self, names: Iterable[str]) -> int:
        mask = 0
        for name in names:
            bit = self._index.get(str(name))
            if bit is not None:
                mask |= 1 << bit
        return mask

    def normalize(self, mask: int) -> int:
        return mask & self._full

    def names_of(self, mask: int) -> set[str]:
        """Restore names by walking set bits, not by scanning the whole vocabulary."""
        mask &= self._full
        out: set[str] = set()
        while mask:
            low = mask & -mask
            bit = low.bit_length() - 1
            out.add(self._names[bit])
            mask ^= low
        return out


def mask_of(vocabulary: Vocabulary, names: Iterable[str]) -> int:
    return vocabulary.mask(names)


def names_of(vocabulary: Vocabulary, mask: int) -> set[str]:
    return vocabulary.names_of(mask)
