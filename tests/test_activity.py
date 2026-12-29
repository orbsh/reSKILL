"""Activity feed, id colours and the layout centre strip (ADR 0013)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from reskill.ext import activity
from reskill.ext.activity import ActivityFeed, ActivityItem
from reskill.id_color import ID_COLOR_SLOTS, id_color, id_color_hue
from tests.fakes import FakeDevice, all_ids, all_texts, run_sync
from tests.harness import fresh_app, register
from reflux.sdk import h


class ActivityFeedCase(unittest.TestCase):
    def test_set_replace_remove_and_owner_filtering(self) -> None:
        feed = ActivityFeed()
        feed.set(ActivityItem(key="job:1", kind="job", owner_id="alice", detail="one"))
        feed.set(ActivityItem(key="job:2", kind="job", owner_id="bob", detail="two"))
        feed.set(ActivityItem(key="sys:1", kind="system", detail="global"))
        self.assertEqual(
            [item.key for item in feed.snapshot("alice")], ["job:1", "sys:1"]
        )
        self.assertEqual([item.key for item in feed.snapshot("bob")], ["job:2", "sys:1"])
        self.assertEqual([item.key for item in feed.snapshot()], ["sys:1"])
        self.assertEqual(len(feed.snapshot("alice")), 2)

        feed.set(ActivityItem(key="job:1", kind="job", owner_id="alice", detail="updated"))
        self.assertEqual(feed.snapshot("alice")[0].detail, "updated")
        self.assertEqual(len(feed.snapshot("alice")), 2)
        feed.remove("job:1")
        self.assertEqual([item.key for item in feed.snapshot("alice")], ["sys:1"])

    def test_connection_signal_is_per_owner_and_receives_updates(self) -> None:
        feed = ActivityFeed()
        alice = FakeDevice()
        alice.data["user"] = "alice"
        bob = FakeDevice()
        bob.data["user"] = "bob"
        alice_signal = feed.connect(alice)
        bob_signal = feed.connect(bob)
        feed.set(ActivityItem(key="job:1", kind="job", owner_id="alice", detail="one"))
        self.assertEqual([item.key for _, item in alice_signal.value], ["job:1"])
        self.assertEqual(bob_signal.value, [])
        feed.set(ActivityItem(key="sys:1", kind="system", detail="global"))
        self.assertEqual([item.key for _, item in alice_signal.value], ["job:1", "sys:1"])
        self.assertEqual([item.key for _, item in bob_signal.value], ["sys:1"])
        feed.remove("sys:1")
        self.assertEqual([item.key for _, item in bob_signal.value], [])

    def test_strip_cap_adds_a_summary(self) -> None:
        feed = ActivityFeed(limit=4)
        for index in range(6):
            feed.set(ActivityItem(key=f"job:{index}", kind="job", owner_id="alice"))
        rows = feed.rows_for("alice")
        self.assertEqual(len(rows), 4)
        self.assertEqual(len([1 for _, item in rows if item.kind != "overflow"]), 3)
        summary = [item for _, item in rows if item.kind == "overflow"][0]
        self.assertEqual(summary.glyph, "+3")
        self.assertIn("另有 3 项活动", summary.detail)

    def test_id_color_is_stable(self) -> None:
        first = id_color("job:abc")
        self.assertEqual(first, id_color("job:abc"))
        self.assertRegex(first, r"^rx-id-\d+$")
        self.assertEqual(id_color_hue("job:abc"), id_color_hue("job:abc"))
        self.assertEqual(ID_COLOR_SLOTS, 24)
        tokens = {id_color(f"job:{index}") for index in range(40)}
        self.assertGreater(len(tokens), 1)


class ActivityLayoutCase(unittest.TestCase):
    def setUp(self) -> None:
        self.app = fresh_app()
        register(self.app, "layout", auth=False)
        self.device = FakeDevice(path="/", app=self.app)
        self.device.data["user"] = "alice"

        @self.app.page("/")
        def page(ctx, match=None):
            return h.text("home", id="home")

        self.feed = activity.feed(self.app)

    def tearDown(self) -> None:
        activity.reset(self.app)

    def _draw(self) -> None:
        run_sync(self.app._draw(self.device))

    def test_strip_renders_keyed_rows_and_detail_panel(self) -> None:
        self.feed.set(ActivityItem(key="job:1", kind="job", owner_id="alice", detail="hello"))
        self.feed.set(ActivityItem(key="job:2", kind="job", owner_id="bob", detail="secret"))
        self._draw()
        frames = self.device.frames
        ids = [node_id for frame in frames for op in frame for node_id in all_ids(op.get("data"))]
        self.assertIn("activity-strip", ids)
        self.assertIn("activity-panel", ids)
        texts = "\n".join(
            text for frame in frames for op in frame for text in all_texts(op.get("data"))
        )
        self.assertIn("hello", texts)
        self.assertNotIn("secret", texts)
        row = [
            op
            for frame in frames
            for op in frame
            if op.get("action") == "append" and op.get("slot", "").endswith("activity.items")
        ]
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["data"]["id"], "activity-job-1-1")
        self.assertIn("rx-activity-item", row[0]["data"]["attrs"]["class"])

    def test_feed_updates_hidden_panel_and_removes_terminal_item(self) -> None:
        self.feed.set(ActivityItem(key="job:1", kind="job", owner_id="alice", detail="old"))
        self._draw()
        before = len(self.device.frames)
        self.feed.set(ActivityItem(key="job:1", kind="job", owner_id="alice", detail="new"))
        after = self.device.frames[before:]
        self.assertTrue(
            any(
                op.get("action") == "set" and op.get("slot", "").endswith("activity.details")
                for frame in after
                for op in frame
            ),
            "the hidden detail slot did not receive the update",
        )
        self.assertIn("new", json.dumps(after, ensure_ascii=False))
        before = len(self.device.frames)
        self.feed.remove("job:1")
        removed = [
            op
            for frame in self.device.frames[before:]
            for op in frame
            if op.get("action") == "remove" and op.get("slot", "").endswith("activity.items")
        ]
        self.assertEqual(len(removed), 1)


class JobsActivityCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.app = fresh_app()
        register(self.app, "jobs", config={"database": str(Path(self._tmp.name) / "jobs.sqlite3")}, auth=False)
        self.module = __import__("sys").modules.get("reskill.extensions.jobs.runner")
        self.device = FakeDevice(path="/jobs", app=self.app)
        self.device.data["user"] = "alice"

    def tearDown(self) -> None:
        os.chdir(self._old)
        self._tmp.cleanup()

    def test_job_tools_publish_and_remove_activity(self) -> None:
        from reskill.core.context import AgentContext

        self.device.data["user"] = "alice"
        module = __import__("sys").modules["reskill.extensions.jobs.extension"]

        # Use the registered job tools through the host hook table.
        async def call_tools():
            return await self.app.hooks.dispatch(
                "llm.tools", AgentContext(user_id="alice", session_id="s1"), None, "hi"
            )

        groups = run_sync(call_tools())
        tools = {tool.name: tool for group in groups or [] for tool in group or []}
        started = json.loads(tools["start_job"].handler({"title": "T", "prompt": "P"}))
        job_id = started["job_id"]
        items = activity.feed(self.app).snapshot("alice")
        self.assertEqual([item.key for item in items], [f"job:{job_id}"])
        self.assertEqual(items[0].kind, "job")
        self.assertEqual(items[0].preset, "workflow")
        self.assertFalse(items[0].active)
        detail = items[0].detail()
        self.assertIn("T", "\n".join(all_texts(detail.model_dump(mode="json", by_alias=True, exclude_none=True))))

        cancelled = json.loads(tools["cancel_job"].handler({"job_id": job_id}))
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(activity.feed(self.app).snapshot("alice"), [])


if __name__ == "__main__":
    unittest.main()
