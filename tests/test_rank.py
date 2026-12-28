"""The rank extension: feedback store, footer island and its vote/comment landings."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from reskill import chat
from reskill.ext import chat_ui
from reskill.extensions.rank.store import RankStore
from reskill.extensions.rank.extension import RankConfig
from tests.fakes import FakeDevice, run_sync
from tests.harness import fresh_app, register


def _walk(node, predicate):
    if isinstance(node, dict):
        if predicate(node):
            return node
        for value in node.values():
            found = _walk(value, predicate)
            if found is not None:
                return found
    elif isinstance(node, (list, tuple)):
        for value in node:
            found = _walk(value, predicate)
            if found is not None:
                return found
    return None


def _texts(node) -> list[str]:
    out: list[str] = []
    found = _walk(node, lambda item: isinstance(item.get("source"), dict))
    if isinstance(found, dict):
        out.append(str(found["source"].get("default", "")))
    return out


def _dump(node) -> str:
    from reflux.sdk import dump

    def wire(item):
        if hasattr(item, "model_dump"):
            return dump(item)
        if isinstance(item, dict):
            return {key: wire(value) for key, value in item.items()}
        if isinstance(item, (list, tuple)):
            return [wire(value) for value in item]
        return item

    return json.dumps(wire(node), ensure_ascii=False)


class RankStoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.path = str(Path(self._dir.name) / "rank.sqlite3")
        self.store = RankStore(self.path)

    def tearDown(self) -> None:
        self.store.close()
        os.chdir(self._old)
        self._dir.cleanup()

    def test_vote_toggles_and_replaces(self) -> None:
        self.assertEqual(self.store.get("k", "u").vote, "")
        self.assertEqual(self.store.set_vote("k", "u", "up").vote, "up")
        self.assertEqual(self.store.get("k", "u").vote, "up")
        self.assertEqual(self.store.set_vote("k", "u", "down").vote, "down")
        self.assertEqual(self.store.set_vote("k", "u", "down").vote, "")

    def test_comment_stays_with_vote_and_trims(self) -> None:
        self.store.set_vote("k", "u", "up")
        updated = self.store.set_comment("k", "u", "  good answer  ")
        self.assertEqual((updated.vote, updated.comment), ("up", "good answer"))
        self.assertEqual(self.store.set_vote("k", "u", "down").comment, "good answer")


class RankContributionCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.path = str(Path(self._dir.name) / "rank.sqlite3")
        self.app = fresh_app()
        register(self.app, "rank", config={"path": self.path}, auth=False)
        self.device = FakeDevice(path="/chat", app=self.app)
        self.device.data["user"] = "alice"
        self.ctx = self.app.context(self.device)
        self.ref = chat.MessageRef(
            row_id="message-7",
            message_id="7",
            session_id="chan-1",
            role="assistant",
            text="hello",
        )

    def tearDown(self) -> None:
        os.chdir(self._old)
        self._dir.cleanup()

    def _footer(self, ref=None):
        [fn] = chat_ui.contributions(self.app, "message_footer")
        return fn(self.ctx, ref or self.ref)

    def test_footer_skips_live_and_user_and_builds_for_stored_assistant(self) -> None:
        live = chat.MessageRef("live-1", None, "chan-1", "assistant", "", live=True)
        user = chat.MessageRef("message-6", "6", "chan-1", "user", "hi")
        self.assertEqual(self._footer(live), [])
        self.assertEqual(self._footer(user), [])
        nodes = self._footer()
        self.assertEqual(len(nodes), 1)
        dumped = _dump(nodes) + _dump(self.device.frames)
        self.assertIn("rx-rank", dumped)
        self.assertIn("👍", dumped)
        self.assertIn("👎", dumped)

    def test_clicking_vote_updates_store_and_rerenders_marked_button(self) -> None:
        self._footer()
        up = [entry for entry in self.device.landings.values() if entry[0].__name__ == "on_vote"]
        self.assertEqual(len(up), 2)
        before = len(self.device.frames)
        up[0][0](None)
        store = RankStore(self.path)
        try:
            self.assertEqual(store.get(self.ref.key, "alice").vote, "up")
        finally:
            store.close()
        frames = json.dumps(self.device.frames[before:], ensure_ascii=False)
        self.assertIn("is-on", frames)
        # clicking the same direction again clears it
        up = [entry for entry in self.device.landings.values() if entry[0].__name__ == "on_vote"]
        up[0][0](None)
        store = RankStore(self.path)
        try:
            self.assertEqual(store.get(self.ref.key, "alice").vote, "")
        finally:
            store.close()

    def test_opening_the_editor_and_saving_a_comment(self) -> None:
        self._footer()
        open_editor = [
            entry for entry in self.device.landings.values()
            if entry[0].__name__ == "open_editor"
        ]
        self.assertEqual(len(open_editor), 1)
        open_editor[0][0](None)
        forms = json.dumps(self.device.frames[-1:], ensure_ascii=False)
        self.assertIn('"tag": "comment"', forms)
        save = [
            entry for entry in self.device.landings.values()
            if entry[0].__name__ == "save_comment"
        ]
        self.assertEqual(len(save), 1)
        save[0][0]({"comment": "  很准确  "})
        store = RankStore(self.path)
        try:
            self.assertEqual(store.get(self.ref.key, "alice").comment, "很准确")
        finally:
            store.close()
        shown = json.dumps(self.device.frames[-1:], ensure_ascii=False)
        self.assertIn("很准确", shown)


if __name__ == "__main__":
    unittest.main()
