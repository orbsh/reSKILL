"""Channel history extension: storage, sidebar, and switching."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from reskill import chat
from reskill.app import build_app
from reskill.core.context import AgentContext
from reskill.core.events import ToolCallCompletedEvent, ToolCallStartedEvent
from reskill.extensions.channel import extension as channel
from reskill.extensions.channel.store import PostgresChannelStore, SQLiteChannelStore
from tests.fakes import FakeDevice, all_ids, run_sync


class FakeModel:
    name = "fake"

    async def reply(self, context):
        yield "hello"


class GatedModel:
    """A model whose reply waits for a per-conversation gate, so a test can keep a turn in flight."""

    name = "gated"

    def __init__(self, gates: dict[str, asyncio.Event], key: str) -> None:
        self.gates = gates
        self.key = key

    async def reply(self, context):
        gate = self.gates.get(self.key)
        if gate is not None:
            await gate.wait()
        yield f"answer {self.key}"


class TestChannelStore(unittest.TestCase):
    def test_messages_and_titles_are_per_channel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            first = store.ensure("u1")
            store.append(first.id, "u1", "user", "first question")
            store.append(first.id, "u1", "assistant", "first answer")
            second = store.create("u1")
            store.append(second.id, "u1", "user", "second question")

            self.assertEqual([item.title for item in store.list("u1")], ["second question", "first question"])
            self.assertEqual(
                [(item.role, item.content) for item in store.messages(first.id, "u1", 10)],
                [("user", "first question"), ("assistant", "first answer")],
            )
            self.assertEqual(store.ensure("u1").id, second.id)

    def test_ensure_prefers_an_occupied_channel_over_a_newer_empty_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            active = store.ensure("u1")
            store.append(active.id, "u1", "user", "real question")
            empty = store.create("u1")
            # A newer empty draft must not steal the default selection on refresh.
            self.assertNotEqual(active.id, empty.id)
            self.assertEqual(store.ensure("u1").id, active.id)

    def test_rename_retitles_only_an_owned_channel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            first = store.ensure("u1")
            store.append(first.id, "u1", "user", "first question")

            store.rename(first.id, "u1", "renamed")
            self.assertEqual(store.list("u1")[0].title, "renamed")
            # An empty title means "unnamed", which the list renders as 新对话.
            store.rename(first.id, "u1", "新对话")
            self.assertEqual(store.list("u1")[0].title, "新对话")
            with self.assertRaises(ValueError):
                store.rename(first.id, "u2", "someone else's")

    def test_a_message_carries_its_tool_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            first = store.ensure("u1")
            rows = '[{"label": "search · rust", "state": "ok", "brief": "三条结果"}]'
            store.append(first.id, "u1", "assistant", "答", rows)
            self.assertEqual(store.messages(first.id, "u1", 10)[0].views, rows)

    def test_an_old_database_gains_the_views_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE channels (id text PRIMARY KEY, user_id text NOT NULL, "
                "title text NOT NULL DEFAULT '', created_at text NOT NULL, last_message_at text);"
                "CREATE TABLE channel_messages (id integer PRIMARY KEY AUTOINCREMENT, "
                "channel_id text NOT NULL, user_id text NOT NULL, role text NOT NULL, "
                "content text NOT NULL, created_at text NOT NULL);"
                "INSERT INTO channels VALUES ('c1', 'u1', '', 'now', NULL);"
                "INSERT INTO channel_messages (channel_id, user_id, role, content, created_at) "
                "VALUES ('c1', 'u1', 'assistant', 'old', 'now');"
            )
            conn.commit()
            conn.close()

            store = SQLiteChannelStore(path)
            messages = store.messages("c1", "u1", 10)
            self.assertEqual([message.content for message in messages], ["old"])
            self.assertEqual(messages[0].views, "")

    def test_sidebar_fast_paths_share_one_query_and_hide_unselected_drafts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            occupied = store.ensure("u1")
            store.append(occupied.id, "u1", "user", "hello")
            draft = store.create("u1")
            self.assertTrue(store.has_messages(occupied.id, "u1"))
            self.assertFalse(store.has_messages(draft.id, "u1"))
            self.assertEqual(
                [c.id for c in store.list_for_sidebar("u1", None)], [occupied.id]
            )
            self.assertEqual(
                {c.id for c in store.list_for_sidebar("u1", draft.id)},
                {occupied.id, draft.id},
            )

    def test_delete_removes_the_channel_and_its_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            first = store.ensure("u1")
            store.append(first.id, "u1", "user", "keep me? no")
            other = store.create("u1")

            store.delete(first.id, "u1")
            self.assertEqual([item.id for item in store.list("u1")], [other.id])
            self.assertEqual(store.messages(first.id, "u1", 10), [])
            with self.assertRaises(ValueError):
                store.delete(first.id, "u1")


class TestPostgresChannelStore(unittest.TestCase):
    def test_warm_connection_caches_and_invalidation(self) -> None:
        calls: list[str] = []

        def handler(sql: str, params: tuple) -> list[dict] | None:
            if "SELECT c.id, c.title, c.kind" in sql:
                return [
                    {"id": "c1", "title": "有消息", "kind": "chat", "task_id": None, "has_messages": True},
                    {"id": "c2", "title": "", "kind": "chat", "task_id": None, "has_messages": False},
                ]
            if "ORDER BY m.id DESC LIMIT" in sql:
                return [{"id": 1, "user_id": "u1", "role": "user", "content": "hello", "views": ""}]
            if "INSERT INTO channel_messages" in sql:
                return [{"id": "c1"}]
            return None

        class Cursor:
            def __init__(self, conn: Connection) -> None:
                self.conn = conn
                self.rows: list[dict] = []
                self.description = None

            def __enter__(self) -> Cursor:
                return self

            def __exit__(self, *_exc: object) -> bool:
                return False

            def execute(self, sql: str, params: tuple = ()) -> None:
                self.conn.conn.calls.append(sql)
                result = self.conn.conn.handler(sql, params)
                if result is None:
                    self.rows = []
                    self.description = None
                else:
                    self.rows = list(result)
                    self.description = [("col",)]

            def fetchall(self) -> list[dict]:
                return list(self.rows)

        class Connection:
            def __init__(self, conn: FakePsycopg) -> None:
                self.conn = conn
                self.closed = False

            def cursor(self) -> Cursor:
                return Cursor(self)

            def close(self) -> None:
                self.closed = True

        class FakePsycopg:
            def __init__(self, handler):
                self.handler = handler
                self.calls = calls
                self.connections: list[Connection] = []

            def connect(self, *_args, **_kwargs) -> Connection:
                conn = Connection(self)
                self.connections.append(conn)
                return conn

        fake_pg = FakePsycopg(handler)
        psycopg_mod = types.ModuleType("psycopg")
        rows_mod = types.ModuleType("psycopg.rows")
        rows_mod.dict_row = lambda *_args, **_kwargs: None
        psycopg_mod.connect = fake_pg.connect  # type: ignore[attr-defined]
        psycopg_mod.rows = rows_mod  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"psycopg": psycopg_mod, "psycopg.rows": rows_mod}):
            store = PostgresChannelStore("host=unused")
        self.assertEqual(len(fake_pg.connections), 1, "init uses the warm connection")

        self.assertEqual([c.id for c in store.list("u1")], ["c1", "c2"])
        self.assertEqual(store.ensure("u1").id, "c1")
        self.assertTrue(store.has_messages("c1", "u1"))
        self.assertFalse(store.has_messages("c2", "u1"))
        self.assertEqual([c.id for c in store.list_for_sidebar("u1", None)], ["c1"])
        self.assertEqual(
            [c.id for c in store.list_for_sidebar("u1", "c2")], ["c1", "c2"]
        )
        self.assertEqual(len(fake_pg.connections), 1, "reads reuse the warm connection")
        self.assertEqual(
            sum("SELECT c.id, c.title, c.kind" in sql for sql in calls),
            1,
            "the sidebar reads one batch snapshot from cache",
        )

        self.assertEqual(len(store.messages("c1", "u1", 5)), 1)
        self.assertEqual(len(store.messages("c1", "u1", 5)), 1)
        self.assertEqual(sum("ORDER BY m.id DESC LIMIT" in sql for sql in calls), 1)
        store.append("c1", "u1", "user", "next")
        self.assertEqual(len(store.list("u1")), 2)
        self.assertEqual(
            sum("SELECT c.id, c.title, c.kind" in sql for sql in calls),
            2,
            "a write invalidates the sidebar snapshot",
        )
        store.messages("c1", "u1", 5)
        self.assertEqual(sum("ORDER BY m.id DESC LIMIT" in sql for sql in calls), 2)
        store.close()
        self.assertTrue(fake_pg.connections[0].closed)


class TestChannelPage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteChannelStore(Path(self.tmp.name) / "channels.sqlite3")
        self.old_factory = chat.settings.model_factory
        chat.settings.model_factory = lambda ctx: FakeModel()
        self.app = build_app(auth=False)
        self.ext = sys.modules["reflux_ext_channel"]
        setattr(self.ext, "store", self.store)
        channel.store = self.store
        chat.settings.channel_store = self.store

    def tearDown(self) -> None:
        chat.settings.model_factory = self.old_factory
        chat.settings.channel_store = None
        chat.settings.channel_view = None
        chat.settings.channel_refresh = None
        setattr(self.ext, "store", None)
        channel.store = None
        self.tmp.cleanup()

    def _draw(self, user: str = "u1") -> FakeDevice:
        device = FakeDevice(path="/chat", app=self.app)
        device.data["user"] = user
        run_sync(self.app._draw(device))
        return device

    def test_sidebar_reads_the_batch_method_without_per_row_probes(self) -> None:
        class SpyStore(SQLiteChannelStore):
            def __init__(self, path: Path) -> None:
                super().__init__(path)
                self.calls: list[object] = []

            def list(self, user_id: str):
                self.calls.append("list")
                return super().list(user_id)

            def has_messages(self, channel_id: str, user_id: str) -> bool:
                self.calls.append("has_messages")
                return super().has_messages(channel_id, user_id)

            def list_for_sidebar(self, user_id: str, selected: str | None):
                self.calls.append(("sidebar", selected))
                return super().list_for_sidebar(user_id, selected)

        spy = SpyStore(Path(self.tmp.name) / "spy.sqlite3")
        channel.store = spy
        chat.settings.channel_store = spy
        occupied = spy.ensure("u1")
        spy.append(occupied.id, "u1", "user", "hello")
        spy.create("u1")
        device = self._draw()
        ctx = self.app.context(device)
        spy.calls.clear()

        rows = channel._entries(ctx, occupied.id)
        self.assertEqual(spy.calls, [("sidebar", occupied.id)])
        self.assertEqual([row[1][0] for row in rows], [occupied.id])

    def test_query_extension_provider_overrides_the_builtin_default(self) -> None:
        async def provider():
            return self.store

        self.app.hooks.channel.store(provider)

        async def choose():
            return await self.app.hooks.channel.store[()]

        self.assertIs(run_sync(choose()), self.store)
        # The startup binder resolves the point once, so the sidebar and chat use the override.
        self.ext.store = None
        chat.settings.channel_store = None
        binders = [
            hook
            for hook in self.app._startup
            if getattr(hook, "__name__", "") == "bind_store"
        ]
        self.assertEqual(len(binders), 1)
        run_sync(binders[0]())
        self.assertIs(self.ext.store, self.store)
        self.assertIs(chat.settings.channel_store, self.store)

    def test_the_builtin_tool_renames_the_current_session(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        session_id = chat.state(ctx).session_id
        self.store.append(session_id, "u1", "user", "hello")
        context = AgentContext(user_id="u1", session_id=session_id)

        async def specs() -> list:
            return await self.app.hooks.dispatch("llm.tools", context, None, "hello")

        tools = [
            item
            for result in run_sync(specs())
            for item in (result or [])
        ]
        tool = next((item for item in tools if item.name == "set_session_title"), None)
        self.assertIsNotNone(tool)
        assert tool is not None
        self.assertEqual(tool.parameters["required"], ["title"])

        result = json.loads(tool.handler({"title": "  新话题  "}))
        self.assertEqual(result, {"ok": True, "title": "新话题"})
        self.assertEqual(self.store.list("u1")[0].title, "新话题")
        self.assertIn("error", json.loads(tool.handler({"title": "   "})))

        # The same extension supplies the instruction that tells the model when to use it.
        async def prompt() -> list:
            return await self.app.hooks.dispatch("llm.system_prompt", context, None, "hello")

        snippets = run_sync(prompt())
        if snippets and isinstance(snippets[0], list):
            snippets = [item for group in snippets for item in group]
        self.assertTrue(any("set_session_title" in snippet for snippet in snippets), snippets)

        # No session/user means no title tool.
        async def anonymous() -> list:
            return await self.app.hooks.dispatch("llm.tools", AgentContext(), None, "hello")

        self.assertNotIn(
            "set_session_title",
            [
                item.name
                for result in run_sync(anonymous())
                for item in (result or [])
            ],
        )

    def test_the_sidebar_lists_channels_and_switches(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)
        old_id = first.session_id

        ids = [
            node_id
            for frame in device.frames
            for op in frame
            for node_id in all_ids(op.get("data"))
        ]
        self.assertIn("layout-shell", ids)
        self.assertIn("channel-sidebar", ids)
        self.assertIn("channel-new", ids)

        signal = device.data["channel_list_signal"]
        self.assertEqual([item[1][1] for item in signal.value], ["新对话"])

        async def scenario() -> None:
            await chat.send(ctx, first, "hello")

        run_sync(scenario())
        self.assertEqual(self.store.messages(old_id, "u1", 10)[0].content, "hello")
        self.assertEqual(self.store.list("u1")[0].title, "hello")
        self.assertEqual([item[1][1] for item in signal.value], ["hello"])
        self.assertEqual(first.messages.shown, ("message-1", "message-2"))
        ids = [
            node_id
            for frame in device.frames
            for op in frame
            if isinstance(op, dict)
            for node_id in all_ids(op.get("data"))
        ]
        self.assertIn("message-1", ids)
        self.assertIn("message-2", ids)

        second = self.store.create("u1")
        channel._refresh(ctx)
        # An unselected empty draft is not history; the selected conversation still lists alone.
        self.assertEqual([item[1][1] for item in signal.value], ["hello"])
        actions = [
            op.get("action")
            for frame in device.frames
            for op in frame
            if isinstance(op, dict)
        ]
        self.assertIn("append", actions)

        ctx.data["channel_id"] = second.id
        ctx.data.pop("chat", None)
        switched = chat.state(ctx)
        self.assertEqual(switched.session_id, second.id)
        self.assertEqual(switched.turns, [])
        self.assertNotEqual(switched.session_id, old_id)
        run_sync(self.app._draw(device))
        self.assertEqual(switched.messages.shown, ())

    def test_a_refresh_finds_the_same_channel_and_history(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, first, "hello")

        run_sync(scenario())
        # A refresh is a new reflux connection; the login token restores the same user, the channel
        # store keeps the selected channel, and the session id comes back with its messages.
        refreshed = self._draw()
        ctx2 = self.app.context(refreshed)
        second = chat.state(ctx2)

        self.assertEqual(second.session_id, first.session_id)
        self.assertEqual([turn.text for turn in second.turns], ["hello", "hello"])
        self.assertEqual([item[1][1] for item in refreshed.data["channel_list_signal"].value], ["hello"])

    def test_a_failed_turn_logs_the_turn_and_renders_a_card(self) -> None:
        class Boom:
            name = "boom"

            async def reply(self, context):
                yield "半句"
                raise RuntimeError("后端拒绝")

        chat.settings.model_factory = lambda ctx: Boom()
        device = self._draw()
        ctx = self.app.context(device)
        state = chat.state(ctx)
        seq = state.seq + 1

        async def scenario() -> None:
            await chat.send(ctx, state, "hi")
            await state.task

        with self.assertLogs("reflux", level="ERROR") as captured:
            run_sync(scenario())

        failed = [record for record in captured.records if record.getMessage() == "chat.turn.failed"]
        self.assertEqual(len(failed), 1)
        fields = getattr(failed[0], "data", {})
        self.assertEqual(fields["turn"], seq)
        self.assertEqual(fields["kind"], "RuntimeError")
        self.assertEqual(fields["user"], "u1")
        self.assertTrue(fields["session"])
        self.assertEqual(fields["chars"], len("半句"))

        # The stored message keeps the half answer and ends with the card, so history agrees with
        # the live row.
        stored = self.store.messages(state.session_id, "u1", 10)
        self.assertEqual(stored[-1].role, "assistant")
        self.assertIn("半句", stored[-1].content)
        self.assertIn(chat.ERROR_HEAD, stored[-1].content)
        self.assertIn(f"第 {seq} 轮", stored[-1].content)
        # The window keeps the failed turn too, which is what a page without a store renders from.
        self.assertEqual(state.turns[-1].role, "assistant")
        self.assertIn(chat.ERROR_HEAD, state.turns[-1].text)
        self.assertIn("这一轮的日志已记录", repr(device.frames))

    def test_assistant_messages_render_markdown(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        state = chat.state(ctx)
        self.store.append(state.session_id, "u1", "assistant", "**粗体**")
        chat._refresh_messages(ctx, state)

        frames = repr(device.frames)
        # The answer carries the markdown format; fluxen turns it into GFM HTML.
        self.assertIn("'format': 'md'", frames)
        # The user's own words are not restyled on the way back.
        self.store.append(state.session_id, "u1", "user", "**原样**")
        chat._refresh_messages(ctx, state)
        self.assertIn("原样", repr(device.frames))

    def test_history_keeps_tool_rows(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        state = chat.state(ctx)
        rows = '[{"label": "search · rust", "state": "ok", "brief": "三条结果"}]'
        self.store.append(state.session_id, "u1", "assistant", "答完了", rows)
        chat._refresh_messages(ctx, state)

        frames = repr(device.frames)
        # The row is rebuilt from the stored data, not from a persisted node.
        self.assertIn("✓ search · rust", frames)
        self.assertIn("三条结果", frames)

    def test_tool_calls_become_live_status_rows(self) -> None:
        class Tools:
            name = "tools"

            async def reply(self, context):
                yield "查一下"
                tool = SimpleNamespace(tool_name="search", tool_args={"q": "rust"})
                yield ToolCallStartedEvent(tool=tool)
                yield ToolCallCompletedEvent(
                    tool=SimpleNamespace(
                        tool_name="search", tool_args={"q": "rust"}, result="三条结果", is_error=False
                    )
                )
                yield "完了"

        chat.settings.model_factory = lambda ctx: Tools()
        device = self._draw()
        ctx = self.app.context(device)
        state = chat.state(ctx)

        async def scenario() -> None:
            await chat.send(ctx, state, "hi")
            await state.task

        run_sync(scenario())
        frames = repr(device.frames)
        self.assertIn("调用中…", frames)
        self.assertIn("✓ search · rust", frames)
        self.assertIn("三条结果", frames)

    def test_a_sink_runs_its_action_then_refreshes_the_list(self) -> None:
        seen: list[str] = []

        sink = channel._then(
            lambda value: seen.append(f"act:{value}"),
            lambda: seen.append("refresh"),
        )
        sink({"title": "x"})
        self.assertEqual(seen, ["act:{'title': 'x'}", "refresh"])

    def test_channel_list_is_a_picker_menu_with_hover_actions(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)

        def nodes(value):
            if isinstance(value, dict):
                if "id" in value:
                    yield value
                for child in value.values():
                    yield from nodes(child)
            elif isinstance(value, list):
                for child in value:
                    yield from nodes(child)

        drawn = [node for frame in device.frames for op in frame if isinstance(op, dict) for node in nodes(op.get("data"))]
        picker = next(node for node in drawn if node.get("id") == "channel-list")
        self.assertEqual(picker["type"], "picker")
        self.assertEqual(picker["slot"]["options"]["name"], "__islands__.chat.channel.channels")
        self.assertTrue(picker.get("roles"), "history rows use the Picker items template")
        template = picker["roles"][0]
        self.assertIn("channel-row-shell", template["attrs"]["class"])
        hole = template["children"][0]
        self.assertEqual(hole["type"], "picker")
        self.assertIn("channel-row", hole["attrs"]["class"])

        rows = [node for node in drawn if str(node.get("id") or "").startswith("channel-row-")]
        self.assertTrue(rows)
        row = rows[-1]
        self.assertNotIn(f"channel-button-{first.session_id}", all_ids(row))
        title = next(child for child in row["children"] if "channel-title" in child.get("attrs", {}).get("class", []))
        self.assertEqual(title["type"], "text")
        self.assertEqual(title["slot"]["value"]["default"], "新对话")
        menu = next(
            child
            for child in row["children"]
            if "channel-menu" in child.get("attrs", {}).get("class", [])
        )
        self.assertEqual(menu["attrs"]["place"], "anchor")
        self.assertEqual(menu["attrs"]["direction"], {"h": "right", "v": "bottom"})
        self.assertEqual(menu["attrs"]["open"], {"toggle": False})
        self.assertTrue(menu["attrs"]["dismiss"])
        self.assertEqual(menu["id"], f"channel-menu-{first.session_id}")
        self.assertEqual(menu["head"]["type"], "loom")
        self.assertEqual(menu["head"]["children"][0]["type"], "button")
        self.assertIn("channel-menu-button", menu["head"]["children"][0]["attrs"]["class"])
        actions = menu["children"]
        self.assertEqual([action["id"] for action in actions], [
            f"channel-rename-{first.session_id}",
            f"channel-delete-{first.session_id}",
        ])
        self.assertTrue(
            all("channel-menu-item" in action["children"][0]["attrs"]["class"] for action in actions)
        )

    def test_selected_row_is_marked_by_class_not_a_left_glyph(self) -> None:
        device = self._draw()

        def nodes(value):
            if isinstance(value, dict):
                if "id" in value:
                    yield value
                for child in value.values():
                    yield from nodes(child)
            elif isinstance(value, list):
                for child in value:
                    yield from nodes(child)

        drawn = [
            node
            for frame in device.frames
            if isinstance(frame, list)
            for op in frame
            if isinstance(op, dict)
            for node in nodes(op.get("data"))
        ]
        rows = [node for node in drawn if str(node.get("id") or "").startswith("channel-row-")]
        self.assertTrue(rows)
        self.assertTrue(
            any("is-selected" in node.get("attrs", {}).get("class", []) for node in rows)
        )
        self.assertNotIn("›", json.dumps(drawn, ensure_ascii=False))

    def test_opening_the_selected_channel_is_a_no_op(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)
        ctx.data["chat"] = first
        channel._open(ctx, first.session_id)
        self.assertIs(ctx.data.get("chat"), first)

    def test_a_row_renames_and_deletes_in_place(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)

        def ids() -> list[str]:
            return [
                node_id
                for frame in device.frames
                for op in frame
                if isinstance(op, dict)
                for node_id in all_ids(op.get("data"))
            ]

        self.assertIn(f"channel-rename-{first.session_id}", ids())
        self.assertIn(f"channel-delete-{first.session_id}", ids())

        # A click goes through `_then(action, refresh)`; the test drives the two halves itself.
        channel._begin_edit(ctx, "rename", first.session_id)
        channel._refresh(ctx)
        run_sync(self.app._draw(device))
        self.assertIn(f"channel-title-{first.session_id}", ids())

        channel._save_title(ctx, first.session_id, {"title": "改过的名字"})
        channel._refresh(ctx)
        self.assertEqual(self.store.list("u1")[0].title, "改过的名字")
        self.assertNotIn("channel_edit", ctx.data)

        channel._begin_edit(ctx, "delete", first.session_id)
        channel._refresh(ctx)
        run_sync(self.app._draw(device))
        self.assertIn(f"channel-confirm-{first.session_id}", ids())

        channel._delete_channel(ctx, first.session_id)
        channel._refresh(ctx)
        # The redraw that follows opens a fresh conversation (`ensure`), so the list is not empty —
        # what matters is that the deleted id is gone and its messages with it.
        self.assertNotIn(first.session_id, [item.id for item in self.store.list("u1")])
        self.assertEqual(self.store.messages(first.session_id, "u1", 10), [])
        fallback = ctx.data.get("channel_id")
        self.assertEqual(fallback, self.store.ensure("u1").id)

    def test_new_channel_does_not_duplicate_an_empty_draft_and_switching_discards_it(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        draft = chat.state(ctx).session_id
        self.assertEqual(len(self.store.list("u1")), 1)

        channel._new(ctx)
        self.assertEqual([item.id for item in self.store.list("u1")], [draft])

        self.store.append(draft, "u1", "user", "first")
        channel._new(ctx)
        channels = self.store.list("u1")
        self.assertEqual(len(channels), 2)
        selected = ctx.data.get("channel_id")
        self.assertNotEqual(selected, draft)
        self.assertTrue(self.store.messages(selected, "u1", 1) == [])

        # Switching back to the real conversation removes the empty draft.
        channel._open(ctx, draft)
        self.assertEqual([item.id for item in self.store.list("u1")], [draft])

    def test_deleting_the_selected_channel_selects_a_fallback_in_the_list(self) -> None:
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx).session_id
        self.store.append(first, "u1", "user", "first")
        second = self.store.create("u1")
        self.store.append(second.id, "u1", "user", "second")
        ctx.data["channel_id"] = first
        channel._refresh(ctx)
        channel._delete_channel(ctx, first)
        channel._refresh(ctx)
        self.assertEqual(ctx.data.get("channel_id"), second.id)
        signal = device.data["channel_list_signal"]
        rows = signal.value
        self.assertEqual([item[1][0] for item in rows], [second.id])
        self.assertTrue(rows[0][1][2])

    def test_switching_channels_keeps_inflight_turns_and_their_rows_separate(self) -> None:
        gates: dict[str, asyncio.Event] = {}
        chat.settings.model_factory = lambda ctx: GatedModel(gates, str(ctx.data.get("channel_id") or ""))
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)
        first_id = first.session_id

        async def scenario() -> None:
            gates[first_id] = asyncio.Event()
            await chat.send(ctx, first, "hi A")
            self.assertTrue(first.busy)

            second_channel = self.store.create("u1")
            second_id = second_channel.id
            gates[second_id] = asyncio.Event()
            channel._open(ctx, second_id)
            await self.app._draw(device)
            second = chat.state(ctx)
            self.assertEqual(second.session_id, second_id)
            self.assertNotEqual(first.slot_key, second.slot_key)

            await chat.send(ctx, second, "hi B")
            self.assertTrue(second.busy)
            assert first.live is not None and second.live is not None
            self.assertNotEqual(first.live.reply.name, second.live.reply.name)
            self.assertNotEqual(first.live.views.name, second.live.views.name)
            self.assertIn(f"live-{second.slot_key}-1", second.messages.shown)
            self.assertNotIn(f"live-{first.slot_key}-1", second.messages.shown)

            gates[second_id].set()
            await second.task
            self.assertEqual(
                [(item.role, item.content) for item in self.store.messages(second_id, "u1", 10)],
                [("user", "hi B"), ("assistant", f"answer {second_id}")],
            )
            # The blocked conversation has only its own user message so far.
            self.assertEqual(
                [(item.role, item.content) for item in self.store.messages(first_id, "u1", 10)],
                [("user", "hi A")],
            )

            mark = len(device.frames)
            gates[first_id].set()
            await first.task
            # The background turn finishes into its own store and Chat, never into the visible page.
            later = [
                op
                for frame in device.frames[mark:]
                for op in frame
                if isinstance(op, dict) and op.get("slot") in ("status", "messages")
            ]
            self.assertEqual(later, [])

            self.assertEqual(
                [(item.role, item.content) for item in self.store.messages(first_id, "u1", 10)],
                [("user", "hi A"), ("assistant", f"answer {first_id}")],
            )
            channel._open(ctx, first_id)
            await self.app._draw(device)
            back = chat.state(ctx)
            self.assertIs(back, first)
            mine = [f"message-{item.id}" for item in self.store.messages(first_id, "u1", 10)]
            theirs = {f"message-{item.id}" for item in self.store.messages(second_id, "u1", 10)}
            self.assertEqual(back.messages.shown, tuple(mine))
            self.assertFalse(set(back.messages.shown) & theirs)

        run_sync(scenario())

    def test_switching_back_restores_an_inflight_chat_and_its_live_row(self) -> None:
        gates: dict[str, asyncio.Event] = {}
        chat.settings.model_factory = lambda ctx: GatedModel(gates, str(ctx.data.get("channel_id") or ""))
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)
        first_id = first.session_id

        async def scenario() -> None:
            gates[first_id] = asyncio.Event()
            await chat.send(ctx, first, "hi A")
            self.assertTrue(first.busy)

            other = self.store.create("u1")
            channel._open(ctx, other.id)
            await self.app._draw(device)
            self.assertEqual(chat.state(ctx).session_id, other.id)

            channel._open(ctx, first_id)
            await self.app._draw(device)
            back = chat.state(ctx)
            self.assertIs(back, first)
            self.assertTrue(back.busy)
            self.assertIn(f"live-{first.slot_key}-1", back.messages.shown)
            self.assertIn("正在回答", back.status_text)

            gates[first_id].set()
            await first.task

        run_sync(scenario())

    def test_deleting_a_channel_discards_its_chat_and_cancels_the_stream(self) -> None:
        gates: dict[str, asyncio.Event] = {}
        chat.settings.model_factory = lambda ctx: GatedModel(gates, str(ctx.data.get("channel_id") or ""))
        device = self._draw()
        ctx = self.app.context(device)
        first = chat.state(ctx)
        first_id = first.session_id

        async def scenario() -> None:
            gates[first_id] = asyncio.Event()
            await chat.send(ctx, first, "hi A")
            await asyncio.sleep(0)
            channel._delete_channel(ctx, first_id)
            self.assertNotIn(first_id, ctx.data.get("chats", {}))
            with self.assertRaises(asyncio.CancelledError):
                await first.task
            self.assertFalse(first.busy)

        run_sync(scenario())


if __name__ == "__main__":
    unittest.main()
