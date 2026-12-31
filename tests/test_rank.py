"""The rank extension: feedback store, footer island and its vote/comment landings."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from reskill import chat
from reskill.channel import ChannelMessage
from reskill.ext import chat_ui
from reskill.extensions.rank.store import SQLiteRankStore
from reskill.extensions.rank.extension import RankConfig
from reskill.rank import RANK_META_KEY, Feedback, FeedbackKey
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
    found = _walk(node, lambda item: isinstance((item.get("slot") or {}).get("value"), dict) if isinstance(item.get("slot"), dict) else isinstance(item.get("source"), dict))
    if isinstance(found, dict):
        binding = (found.get("slot") or {}).get("value") if isinstance(found.get("slot"), dict) else found.get("source")
        if isinstance(binding, dict):
            out.append(str(binding.get("default", "")))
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
        self.store = SQLiteRankStore(self.path)
        self.key = FeedbackKey("chan-1", "7")

    def tearDown(self) -> None:
        self.store.close()
        os.chdir(self._old)
        self._dir.cleanup()

    def test_vote_toggles_and_replaces(self) -> None:
        self.assertEqual(self.store.load_many([self.key], "u"), {})
        self.assertEqual(self.store.set_vote(self.key, "u", "up").vote, "up")
        self.assertEqual(
            self.store.load_many([self.key], "u")[self.key], Feedback(vote="up", comment="")
        )
        self.assertEqual(self.store.set_vote(self.key, "u", "down").vote, "down")
        self.assertEqual(self.store.set_vote(self.key, "u", "down").vote, "")

    def test_comment_stays_with_vote_and_trims(self) -> None:
        self.store.set_vote(self.key, "u", "up")
        updated = self.store.set_comment(self.key, "u", "  good answer  ")
        self.assertEqual((updated.vote, updated.comment), ("up", "good answer"))
        self.assertEqual(self.store.set_vote(self.key, "u", "down").comment, "good answer")

    def test_load_many_is_one_batch_and_filters_owner(self) -> None:
        other = FeedbackKey("chan-1", "8")
        self.store.set_vote(self.key, "u", "up")
        self.store.set_vote(other, "u", "down")
        self.store.set_vote(self.key, "other", "down")
        loaded = self.store.load_many([self.key, other, FeedbackKey("chan-2", "9")], "u")
        self.assertEqual(
            loaded,
            {self.key: Feedback(vote="up"), other: Feedback(vote="down")},
        )


class RankContributionCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.path = str(Path(self._dir.name) / "rank.sqlite3")
        self.app = fresh_app()
        register(self.app, "rank", config={"path": self.path}, auth=False)
        for hook in self.app._startup:
            run_sync(hook())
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
        for hook in self.app._shutdown:
            hook()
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
        self.assertIn("rx-icon-thumb_up", dumped)
        self.assertIn("rx-icon-thumb_down", dumped)
        self.assertIn("rx-icon-comment", dumped)

    def test_clicking_vote_updates_store_and_rerenders_marked_button(self) -> None:
        self._footer()
        up = [entry for entry in self.device.landings.values() if entry[0].__name__ == "on_vote"]
        self.assertEqual(len(up), 2)
        before = len(self.device.frames)
        up[0][0](None)
        store = SQLiteRankStore(self.path)
        try:
            self.assertEqual(
                store.load_many([FeedbackKey("chan-1", "7")], "alice")[
                    FeedbackKey("chan-1", "7")
                ].vote,
                "up",
            )
        finally:
            store.close()
        frames = json.dumps(self.device.frames[before:], ensure_ascii=False)
        self.assertIn("is-on", frames)
        # clicking the same direction again clears it
        up = [entry for entry in self.device.landings.values() if entry[0].__name__ == "on_vote"]
        up[0][0](None)
        store = SQLiteRankStore(self.path)
        try:
            self.assertEqual(
                store.load_many([FeedbackKey("chan-1", "7")], "alice")[
                    FeedbackKey("chan-1", "7")
                ].vote,
                "",
            )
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
        store = SQLiteRankStore(self.path)
        try:
            key = FeedbackKey("chan-1", "7")
            self.assertEqual(store.load_many([key], "alice")[key].comment, "很准确")
        finally:
            store.close()
        shown = json.dumps(self.device.frames[-1:], ensure_ascii=False)
        self.assertIn("很准确", shown)

    def test_footer_takes_initial_feedback_from_message_meta(self) -> None:
        ref = chat.MessageRef(
            row_id="message-8",
            message_id="8",
            session_id="chan-1",
            role="assistant",
            text="hello",
            meta={RANK_META_KEY: {"vote": "up", "comment": "很准确"}},
        )
        self._footer(ref)
        dumped = _dump(self.device.frames)
        self.assertIn("is-on", dumped)
        self.assertIn("很准确", dumped)

    def test_channel_message_meta_reaches_the_footer_contribution(self) -> None:
        message = ChannelMessage(
            role="assistant",
            content="hello",
            id="7",
            meta={RANK_META_KEY: {"vote": "down", "comment": "很好"}},
        )
        chat._message_node(message, "message-7", ctx=self.ctx, session_id="chan-1")
        dumped = _dump(self.device.frames)
        self.assertIn("is-on", dumped)
        self.assertIn("很好", dumped)


class RankProviderOverrideCase(unittest.TestCase):
    def test_query_extension_store_overrides_sqlite_fallback(self) -> None:
        class MemoryStore:
            def __init__(self) -> None:
                self.loaded: list[list[FeedbackKey]] = []
                self.data: dict[tuple[FeedbackKey, str], Feedback] = {}

            def load_many(self, keys, user_id):
                self.loaded.append(list(keys))
                return {key: self.data[(key, user_id)] for key in keys if (key, user_id) in self.data}

            def set_vote(self, key, user_id, vote):
                current = self.data.get((key, user_id), Feedback())
                next_vote = "" if current.vote == vote else vote
                self.data[(key, user_id)] = Feedback(next_vote, current.comment)
                return self.data[(key, user_id)]

            def set_comment(self, key, user_id, comment):
                current = self.data.get((key, user_id), Feedback())
                self.data[(key, user_id)] = Feedback(current.vote, comment.strip())
                return self.data[(key, user_id)]

        old = os.getcwd()
        with tempfile.TemporaryDirectory() as where:
            os.chdir(where)
            try:
                app = fresh_app()
                register(app, "rank", config={"path": str(Path(where) / "rank.sqlite3")}, auth=False)
                custom = MemoryStore()
                key = FeedbackKey("chan-1", "7")

                async def provider():
                    return custom

                app.hooks.rank.store(provider)
                for hook in app._startup:
                    run_sync(hook())

                async def choose():
                    return await app.hooks.rank.store[()]

                self.assertIs(run_sync(choose()), custom)
                device = FakeDevice(path="/chat", app=app)
                device.data["user"] = "alice"
                ctx = app.context(device)
                [fn] = chat_ui.contributions(app, "message_footer")
                fn(
                    ctx,
                    chat.MessageRef(
                        row_id="message-7",
                        message_id="7",
                        session_id="chan-1",
                        role="assistant",
                        text="hello",
                    ),
                )
                self.assertEqual(custom.loaded, [[key]])
                for hook in app._shutdown:
                    hook()
            finally:
                os.chdir(old)


if __name__ == "__main__":
    unittest.main()
