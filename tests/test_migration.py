"""Old SkillForge blocks → reSKILL cards: conversion, dry-run, migration, invariance."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from reskill.cards import card_node
from reskill.extensions.channel.store import SQLiteChannelStore
from reskill.migrate import (
    LegacyMessage,
    LegacySession,
    MigrationError,
    block_to_card,
    blocks_to_views,
    migrate,
)

SAMPLE_TABLE = {
    "type": "table",
    "title": "订单",
    "payload": [{"订单号": "SO1", "金额": 12}, {"订单号": "SO2", "金额": 30}],
}
SAMPLE_CHART = {
    "type": "chart",
    "title": "趋势",
    "payload": {
        "xAxis": {"type": "category", "data": ["1月", "2月"]},
        "series": [{"name": "金额", "type": "line", "data": [12, 30]}],
    },
}
SAMPLE_IMAGE = {"type": "image", "image_url": "https://example.com/a.png", "prompt": "产品图"}
SAMPLE_FORM = {
    "type": "form",
    "payload": {
        "title": "出差申请",
        "fields": [{"name": "receiver", "label": "收件人"}, {"name": "phone", "label": "电话"}],
    },
}


class FakeSource:
    def __init__(self, sessions: list[LegacySession]) -> None:
        self._sessions = sessions
        self.calls = 0

    def sessions(self) -> list[LegacySession]:
        self.calls += 1
        return self._sessions

    def memory_counts(self) -> dict[str, int]:
        return {"session_messages": 2, "session_checkpoints": 1, "memories": 4}


class TestBlocks(unittest.TestCase):
    def test_table_card_keeps_headers_and_cells(self) -> None:
        card = block_to_card(SAMPLE_TABLE)
        self.assertEqual(card["kind"], "table")
        self.assertEqual([field["title"] for field in card["fields"]], ["订单号", "金额"])
        self.assertEqual(card["rows"], [["SO1", "12"], ["SO2", "30"]])
        self.assertIsNotNone(card_node(card))

    def test_table_rows_of_arrays_get_named_columns(self) -> None:
        card = block_to_card({"type": "table", "payload": [["a", "b"], ["c", "d"]]})
        self.assertEqual(len(card["fields"]), 2)
        self.assertEqual(card["rows"], [["a", "b"], ["c", "d"]])

    def test_echarts_line_chart_becomes_a_g2_spec(self) -> None:
        card = block_to_card(SAMPLE_CHART)
        self.assertEqual(card["kind"], "chart")
        self.assertEqual(card["title"], "趋势")
        child = card["spec"]["children"][0]
        self.assertEqual(child["type"], "line")
        self.assertEqual(child["encode"], {"x": "x", "y": "y"})
        self.assertEqual(child["data"], [{"x": "1月", "y": 12}, {"x": "2月", "y": 30}])
        self.assertIsNotNone(card_node(card))

    def test_g2_chart_passes_through(self) -> None:
        spec = {"type": "interval", "data": [{"k": "A", "v": 1}], "encode": {"x": "k", "y": "v"}}
        card = block_to_card({"type": "chart", "payload": spec})
        self.assertEqual(card["spec"], spec)

    def test_image_and_form_cards(self) -> None:
        image = block_to_card(SAMPLE_IMAGE)
        self.assertEqual(image["kind"], "image")
        self.assertEqual(image["src"], "https://example.com/a.png")
        self.assertEqual(image["alt"], "产品图")

        form = block_to_card(SAMPLE_FORM)
        self.assertEqual(form["kind"], "form")
        self.assertEqual(form["title"], "出差申请")
        self.assertEqual(form["fields"], ["收件人", "电话"])
        self.assertIsNotNone(card_node(form))

    def test_unknown_or_malformed_blocks_are_failures_not_exceptions(self) -> None:
        with self.assertRaises(MigrationError):
            block_to_card({"type": "notification"})
        with self.assertRaises(MigrationError):
            block_to_card({"type": "chart", "payload": {"series": []}})
        views, failures = blocks_to_views([SAMPLE_TABLE, {"type": "nope"}], message_id=9)
        self.assertEqual(json.loads(views)[0]["kind"], "table")
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].message_id, 9)
        self.assertEqual(failures[0].kind, "nope")


class TestMigration(unittest.TestCase):
    def _sessions(self) -> list[LegacySession]:
        return [
            LegacySession(
                id="sess-1",
                user_id="u1",
                title="旧对话",
                messages=[
                    LegacyMessage(id=1, role="user", content="你好", blocks=[]),
                    LegacyMessage(
                        id=2,
                        role="assistant",
                        content="结果",
                        blocks=[SAMPLE_TABLE, SAMPLE_CHART, SAMPLE_IMAGE, SAMPLE_FORM],
                    ),
                    LegacyMessage(id=3, role="assistant", content="坏块", blocks=[{"type": "nope"}]),
                ],
            ),
            LegacySession(
                id="sess-2",
                user_id="u2",
                title="",
                messages=[LegacyMessage(id=4, role="user", content="hi", blocks=[])],
            ),
        ]

    def test_dry_run_counts_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            report = migrate(FakeSource(self._sessions()), store, dry_run=True)
            self.assertTrue(report.dry_run)
            self.assertEqual(report.sessions, 2)
            self.assertEqual(report.messages, 4)
            self.assertEqual(report.blocks_total, 5)
            self.assertEqual(report.blocks_converted, 4)
            self.assertEqual(report.blocks_failed, 1)
            self.assertEqual(report.failure_types, {"nope": 1})
            self.assertEqual(report.channels_written, 0)
            self.assertEqual(store.list("u1"), [])
            self.assertTrue(report.invariance_ok)

    def test_migration_preserves_sessions_messages_and_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            report = migrate(FakeSource(self._sessions()), store)
            self.assertFalse(report.dry_run)
            self.assertEqual(report.channels_written, 2)
            self.assertEqual(report.messages_written, 4)
            self.assertTrue(report.invariance_ok)
            self.assertEqual(report.invariance["sessions_checked"], 2)

            channels = store.list("u1")
            self.assertEqual([channel.id for channel in channels], ["sess-1"])
            self.assertEqual(channels[0].title, "旧对话")
            messages = store.messages("sess-1", "u1", 10)
            self.assertEqual([message.content for message in messages], ["你好", "结果", "坏块"])
            cards = json.loads(messages[1].views)
            self.assertEqual([card["kind"] for card in cards], ["table", "chart", "image", "form"])
            self.assertEqual(messages[2].views, "", "a failed block leaves the message text intact")
            self.assertEqual([channel.id for channel in store.list("u2")], ["sess-2"])


if __name__ == "__main__":
    unittest.main()
