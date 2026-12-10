"""Vocabulary and mask arithmetic."""

from __future__ import annotations

import unittest

from reskill.masks import Vocabulary, mask_of, names_of


class TestVocabulary(unittest.TestCase):
    def test_order_is_stable_and_deduped(self) -> None:
        first = Vocabulary(["b", "a", "b"])
        second = Vocabulary(["a", "b"])
        self.assertEqual(first.names, ("a", "b"))
        self.assertEqual(first.generation, second.generation)

    def test_mask_and_restore_roundtrip(self) -> None:
        vocab = Vocabulary(["a", "b", "c"])
        mask = mask_of(vocab, ["a", "c", "unknown"])
        self.assertEqual(names_of(vocab, mask), {"a", "c"})

    def test_width_edges(self) -> None:
        for size in (0, 1, 64, 65):
            names = [f"s{index}" for index in range(size)]
            vocab = Vocabulary(names)
            self.assertEqual(vocab.full(), (1 << size) - 1)
            mask = vocab.mask(names[::2])
            self.assertEqual(vocab.names_of(mask), set(names[::2]))

    def test_normalize_drops_bits_past_the_vocabulary(self) -> None:
        vocab = Vocabulary(["a"])
        self.assertEqual(vocab.normalize((1 << 40) | 1), 1)

    def test_difference_and_complement(self) -> None:
        vocab = Vocabulary(["a", "b", "c"])
        allow = mask_of(vocab, {"a", "b"})
        deny = mask_of(vocab, {"b"})
        self.assertEqual(names_of(vocab, allow & ~deny), {"a"})

    def test_generation_changes_with_names(self) -> None:
        self.assertNotEqual(Vocabulary(["a"]).generation, Vocabulary(["a", "b"]).generation)

    def test_requirement_mask_is_a_superset_test(self) -> None:
        vocab = Vocabulary(["a", "b", "c"])
        held = mask_of(vocab, {"a", "b", "c"})
        req = mask_of(vocab, {"a", "c"})
        self.assertEqual(held & req, req)
        self.assertNotEqual(mask_of(vocab, {"a"}) & req, req)


if __name__ == "__main__":
    unittest.main()
