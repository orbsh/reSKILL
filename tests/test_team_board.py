"""Team-scoped tasks, team memory, tag forests, task channels and @agent (ADR 0015)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from reskill import chat
from reskill.core.context import AgentContext
from reskill.extensions.channel.store import SQLiteChannelStore
from reskill.extensions.jobs.store import SQLiteJobStore
from tests.fakes import FakeDevice, run_sync
from tests.harness import fresh_app, register


class TeamStoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.store = SQLiteJobStore(str(Path(self._dir.name) / "jobs.sqlite3"))

    def tearDown(self) -> None:
        self.store.close()
        os.chdir(self._old)
        self._dir.cleanup()

    def test_team_scope_is_explicit_and_visible_only_to_members(self) -> None:
        self.store.ensure_team("acme", "Acme")
        self.store.add_team_member("acme", "u1")
        personal = self.store.enqueue("mine", "p", owner="u1")
        team_task = self.store.enqueue("ours", "p", owner="u1", scope_kind="team", scope_id="acme")
        self.assertEqual(personal.scope_kind, "user")
        self.assertEqual(team_task.scope_kind, "team")
        self.assertEqual({job.id for job in self.store.list_visible("u1")}, {team_task.id, personal.id})
        self.assertEqual([job.id for job in self.store.list_visible("u2")], [])
        self.assertIsNone(self.store.get_for_user(team_task.id, "u2"))
        self.assertIsNotNone(self.store.get_for_user(team_task.id, "u1"))
        self.store.add_team_member("acme", "u2")
        self.assertIsNotNone(self.store.get_for_user(team_task.id, "u2"))

    def test_team_task_needs_team_and_parent_stays_in_scope(self) -> None:
        with self.assertRaises(ValueError):
            self.store.enqueue("x", "p", owner="u1", scope_kind="team")
        self.store.ensure_team("acme")
        self.store.add_team_member("acme", "u1")
        parent = self.store.enqueue("parent", "p", owner="u1", scope_kind="team", scope_id="acme")
        child = self.store.enqueue(
            "child", "p", owner="u1", scope_kind="team", scope_id="acme", parent_id=parent.id
        )
        self.assertEqual(child.parent_id, parent.id)
        with self.assertRaises(ValueError):
            self.store.enqueue("bad", "p", owner="u1", parent_id=parent.id)
        with self.assertRaises(ValueError):
            self.store.set_parent(parent.id, "u1", child.id)

    def test_team_memory_revision_and_policy(self) -> None:
        self.store.ensure_team("sales", "Sales")
        self.store.add_team_member("sales", "u1")
        policy = self.store.get_policy("sales")
        assert policy is not None
        self.assertEqual(policy.kind, "task_policy")
        self.assertIn("Gitea", policy.body)
        self.store.set_policy("sales", "按区域分类", "u1")
        self.assertEqual(self.store.get_policy("sales").revision, 2)
        memory = self.store.memory_put("sales", "客户名单", "A 客户", "u1")
        updated = self.store.memory_put(
            "sales", "客户名单", "A 客户 + B 客户", "u1", memory_id=memory.id
        )
        self.assertEqual(updated.revision, 2)
        history = self.store.memory_revisions(memory.id, "sales")
        self.assertEqual([item.revision for item in history], [1, 2])
        restored = self.store.memory_restore(memory.id, "sales", 1, "u1")
        self.assertEqual(restored.body, "A 客户")
        self.assertEqual(restored.revision, 3)
        with self.assertRaises(ValueError):
            self.store.memory_delete(policy.id, "sales", "u1")
        self.assertTrue(self.store.memory_delete(memory.id, "sales", "u1"))

    def test_tag_forest_is_scoped_and_one_tag_per_tree(self) -> None:
        self.store.ensure_team("eng", "Eng")
        self.store.add_team_member("eng", "u1")
        tree = self.store.tag_tree_create("team", "eng", "状态")
        other = self.store.tag_tree_create("user", "u1", "个人")
        todo = self.store.tag_node_add(tree.id, "待处理")
        doing = self.store.tag_node_add(tree.id, "进行中")
        task = self.store.enqueue("t", "p", owner="u1", scope_kind="team", scope_id="eng")
        self.store.set_task_tag(task.id, "u1", todo.id)
        self.store.set_task_tag(task.id, "u1", doing.id)
        self.assertEqual([tag.name for tag in self.store.task_tags(task.id)], ["进行中"])
        personal_task = self.store.enqueue("me", "p", owner="u1")
        with self.assertRaises(ValueError):
            self.store.set_task_tag(personal_task.id, "u1", todo.id)
        personal_node = self.store.tag_node_add(other.id, "x")
        self.store.set_task_tag(personal_task.id, "u1", personal_node.id)
        self.assertEqual([tag.name for tag in self.store.task_tags(personal_task.id)], ["x"])

    def test_rank_schedule_and_tag_path(self) -> None:
        task = self.store.enqueue("ranked", "p", owner="u1")
        ranked = self.store.set_rank(task.id, "u1", "importance", 7)
        assert ranked is not None
        self.assertEqual(ranked.importance, 5)
        self.assertEqual(self.store.set_rank(task.id, "u1", "priority", 2).priority, 2)
        scheduled = self.store.set_scheduled(task.id, "u1", "2999-01-01T00:00:00+00:00")
        assert scheduled is not None
        self.assertEqual(scheduled.status, "scheduled")
        self.assertIsNone(self.store.claim())
        queued = self.store.set_scheduled(task.id, "u1", None)
        assert queued is not None
        self.assertEqual(queued.status, "queued")
        tree = self.store.tag_tree_create("user", "u1", "状态")
        root = self.store.tag_node_add(tree.id, "待办")
        leaf = self.store.tag_node_add(tree.id, "进行中", root.id)
        updated = self.store.set_task_tag_path(task.id, "u1", tree.id, [root.id, leaf.id])
        assert updated is not None
        self.assertEqual([n.id for n in self.store.task_tag_path(task.id, tree.id)], [root.id, leaf.id])
        with self.assertRaises(ValueError):
            self.store.set_task_tag_path(task.id, "u1", tree.id, [leaf.id])
        self.store.set_task_tag_path(task.id, "u1", tree.id, [])
        self.assertEqual(self.store.task_tag_path(task.id, tree.id), [])

    def test_task_edits_write_revisions(self) -> None:
        task = self.store.enqueue("old", "p", owner="u1")
        updated = self.store.update_task(task.id, "u1", title="new", prompt="q", expected_revision=1)
        assert updated is not None
        self.assertEqual(updated.revision, 2)
        self.assertIsNone(self.store.update_task(task.id, "u2", title="bad"))
        with self.assertRaises(ValueError):
            self.store.update_task(task.id, "u1", title="stale", expected_revision=1)
        revisions = self.store.task_revisions(task.id, actor="u1")
        self.assertEqual([(item.revision, item.title) for item in revisions], [(1, "old"), (2, "new")])


class TaskChannelCase(unittest.TestCase):
    def test_task_channel_membership_and_author(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            channel = store.create("u1", "任务", kind="task", task_id="t1")
            self.assertEqual(channel.kind, "task")
            self.assertEqual(channel.task_id, "t1")
            self.assertEqual(store.messages(channel.id, "u1", 10), [])
            store.add_member(channel.id, "u1", "u2")
            store.append(channel.id, "u2", "user", "hi")
            self.assertEqual([(m.content, m.author) for m in store.messages(channel.id, "u1", 10)], [("hi", "u2")])
            self.assertEqual([c.id for c in store.list("u2")], [channel.id])
            self.assertEqual([c.id for c in store.list_for_sidebar("u2", None)], [channel.id])
            with self.assertRaises(ValueError):
                store.append(channel.id, "u3", "user", "nope")
            with self.assertRaises(ValueError):
                store.add_member(channel.id, "u3", "u4")
            store.remove_member(channel.id, "u1", "u2")
            self.assertFalse(store.is_member(channel.id, "u2"))
            self.assertEqual(store.messages(channel.id, "u2", 10), [])


class ChatMentionCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteChannelStore(Path(self._tmp.name) / "channels.sqlite3")
        self._old_factory = chat.settings.model_factory
        self._old_store = chat.settings.channel_store
        chat.settings.channel_store = self.store
        self.calls: list[str] = []

        class Fake:
            name = "fake"

            async def reply(self, context):
                self_outer.calls.append(context[-1].text)
                yield "agent answer"

        self_outer = self

        class FakeFactory:
            def __call__(self, ctx):
                return Fake()

        self.factory = FakeFactory()
        chat.settings.model_factory = self.factory
        self.device = FakeDevice(path="/chat")
        self.ctx = None

    def tearDown(self) -> None:
        chat.settings.model_factory = self._old_factory
        chat.settings.channel_store = self._old_store
        self._tmp.cleanup()

    def test_only_at_agent_triggers_a_turn(self) -> None:
        from reskill.app import build_app

        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        device.data["user"] = "u1"
        ctx = app.context(device)
        channel = self.store.create("u1", "task", kind="task", task_id="t1")
        self.store.add_member(channel.id, "u1", "u2")
        ctx.data["channel_id"] = channel.id
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "hello humans")
            await asyncio.sleep(0)
            await chat.send(ctx, state, "@agent please help")
            await state.task

        run_sync(scenario())
        self.assertEqual(self.calls, ["@agent please help"])
        rows = self.store.messages(channel.id, "u1", 10)
        self.assertEqual([(m.role, m.content) for m in rows], [
            ("user", "hello humans"),
            ("user", "@agent please help"),
            ("assistant", "agent answer"),
        ])


class EmbeddedTaskChatCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteChannelStore(Path(self._tmp.name) / "channels.sqlite3")
        self._old_factory = chat.settings.model_factory
        self._old_store = chat.settings.channel_store
        chat.settings.channel_store = self.store
        chat.settings.model_factory = lambda ctx: type("M", (), {"name": "fake"})()
        self.device = FakeDevice(path="/jobs")

    def tearDown(self) -> None:
        chat.settings.model_factory = self._old_factory
        chat.settings.channel_store = self._old_store
        self._tmp.cleanup()

    def test_embedded_task_chat_is_a_fresh_session_with_channel_history(self) -> None:
        from reskill.app import build_app

        app = build_app(auth=False)
        device = FakeDevice(path="/jobs", app=app)
        device.data["user"] = "u1"
        ctx = app.context(device)
        channel = self.store.create("u1", "任务", kind="task", task_id="t1")
        self.store.append(channel.id, "u1", "user", "之前的话")
        first = chat.embedded_state(ctx, channel.id)
        self.assertEqual(first.session_id, channel.id)
        self.assertEqual(first.surface, "jobs")
        self.assertEqual([turn.text for turn in first.turns], ["之前的话"])
        self.assertEqual(first.messages_slot, "jobs.chat.messages")
        self.assertNotEqual(first.slot_key, chat.slot_key_for(channel.id))
        self.assertIs(ctx.data.get("jobs_chat"), first)
        second = chat.embedded_state(ctx, channel.id)
        self.assertIsNot(second, first)
        self.assertEqual([turn.text for turn in second.turns], ["之前的话"])
        chat.discard_embedded(ctx)
        self.assertIsNone(ctx.data.get("jobs_chat"))
        # the main chat surface's selected channel is untouched
        self.assertIsNone(ctx.data.get("channel_id"))


class TeamToolsCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getcwd()
        self._dir = tempfile.TemporaryDirectory()
        os.chdir(self._dir.name)
        self.channels = SQLiteChannelStore(str(Path(self._dir.name) / "channels.sqlite3"))
        self._old_channel = chat.settings.channel_store
        chat.settings.channel_store = self.channels
        self.app = fresh_app()
        register(
            self.app,
            "jobs",
            config={"database": str(Path(self._dir.name) / "jobs.sqlite3"), "poll_interval": 0.05},
            auth=False,
        )
        self.device = FakeDevice(path="/jobs", app=self.app)
        self.device.data["user"] = "u1"

    def tearDown(self) -> None:
        chat.settings.channel_store = self._old_channel
        os.chdir(self._old)
        self._dir.cleanup()

    def _tools(self, context):
        async def call():
            return await self.app.hooks.dispatch("llm.tools", context, None, "hello")

        return {item.name: item for group in run_sync(call()) for item in (group or [])}

    def test_tools_create_team_task_memory_and_channel_invite(self) -> None:
        tools = self._tools(AgentContext(user_id="u1", session_id="s1"))
        created = json.loads(tools["create_team"].handler({"name": "Acme", "team_id": "acme"}))
        self.assertEqual(created["team_id"], "acme")
        tools = self._tools(AgentContext(user_id="u1", session_id="s1"))
        joined = json.loads(tools["add_team_member"].handler({"user_id": "u3"}))
        self.assertTrue(joined["ok"])
        context = AgentContext(user_id="u1", session_id="s1", metadata={"team_id": "acme"})
        tools = self._tools(context)
        policy = json.loads(tools["get_team_policy"].handler({}))
        self.assertIn("Gitea", policy["body"])
        started = json.loads(tools["start_job"].handler({"title": "Team work", "prompt": "do", "scope": "team"}))
        self.assertEqual(started["scope_kind"], "team")
        self.assertEqual(started["scope_id"], "acme")
        self.assertTrue(started["channel_id"])
        self.assertTrue(self.channels.is_member(started["channel_id"], "u1"))
        invited = json.loads(tools["invite_task_member"].handler({"job_id": started["job_id"], "user_id": "u2"}))
        self.assertTrue(invited["ok"])
        self.assertTrue(self.channels.is_member(started["channel_id"], "u2"))
        self.assertFalse(self.channels.is_member(started["channel_id"], "u3"))
        # u2 (not team member) cannot read team memory through tools, but can use its channel.
        u2_tools = self._tools(AgentContext(user_id="u2", session_id="s2"))
        self.assertIn("error", json.loads(u2_tools["team_memory_list"].handler({})))
        memory = json.loads(tools["team_memory_put"].handler({"title": "note", "body": "text"}))
        self.assertEqual(memory["revision"], 1)
        tree = json.loads(tools["create_tag_tree"].handler({"name": "状态", "scope": "team"}))
        node = json.loads(tools["add_tag_node"].handler({"tree_id": tree["id"], "name": "待办"}))
        tagged = json.loads(tools["tag_task"].handler({"job_id": started["job_id"], "tag_node_id": node["id"]}))
        self.assertEqual(tagged["tags"], ["待办"])


if __name__ == "__main__":
    unittest.main()
