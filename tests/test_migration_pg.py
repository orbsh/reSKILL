"""Real PostgreSQL source for `reskill-migrate` (the fake-source tests cover conversion only)."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

try:
    import psycopg
except ImportError:  # pragma: no cover - optional test dependency
    psycopg = None  # type: ignore[assignment]

from reskill.extensions.channel.store import SQLiteChannelStore
from reskill.migrate import PostgresLegacySource, main, migrate
from tests.test_memory_pg import _free_port, _postgres_bin

SAMPLE = [
    {
        "type": "table",
        "title": "订单",
        "payload": [{"订单号": "SO1", "金额": 12}],
    },
    {
        "type": "chart",
        "title": "趋势",
        "payload": {
            "xAxis": {"type": "category", "data": ["1月"]},
            "series": [{"name": "金额", "type": "line", "data": [12]}],
        },
    },
    {"type": "image", "image_url": "https://example.com/a.png", "prompt": "产品图"},
    {
        "type": "form",
        "payload": {"title": "申请", "fields": [{"name": "who", "label": "申请人"}]},
    },
]


@unittest.skipUnless(psycopg is not None and _postgres_bin() is not None, "needs psycopg and postgres")
class TestPostgresSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        binary, share = _postgres_bin()  # type: ignore[misc]
        cls.binary = binary
        cls.data = root / "data"
        cls.port = _free_port()
        command = [
            str(binary / "initdb"),
            "-D",
            str(cls.data),
            "-A",
            "trust",
            "-U",
            "postgres",
            "--no-locale",
            "-E",
            "UTF8",
        ]
        if share is not None:
            command[1:1] = ["-L", str(share)]
        import subprocess

        subprocess.run(command, check=True, capture_output=True, text=True)
        subprocess.run(
            [
                str(binary / "pg_ctl"),
                "-D",
                str(cls.data),
                "-o",
                f"-k {root} -p {cls.port} -h 127.0.0.1",
                "-l",
                str(root / "postgres.log"),
                "start",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        cls.dsn = f"postgresql://postgres@127.0.0.1:{cls.port}/postgres"
        with psycopg.connect(cls.dsn) as conn:  # type: ignore[union-attr]
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE agent_sessions (
                        id text PRIMARY KEY,
                        user_id text NOT NULL,
                        title text,
                        created_at timestamptz DEFAULT now(),
                        deleted_at timestamptz
                    );
                    CREATE TABLE session_messages (
                        id bigint PRIMARY KEY,
                        user_id text NOT NULL,
                        session_id text NOT NULL,
                        role text NOT NULL,
                        content text NOT NULL,
                        blocks jsonb,
                        deleted_at timestamptz
                    );
                    CREATE TABLE session_message_blocks (
                        id bigserial PRIMARY KEY,
                        message_id bigint,
                        user_id text,
                        session_id text,
                        block jsonb,
                        deleted_at timestamptz
                    );
                    CREATE TABLE session_checkpoints (
                        id bigserial PRIMARY KEY,
                        user_id text,
                        session_id text,
                        deleted_at timestamptz
                    );
                    CREATE TABLE memories (
                        id bigserial PRIMARY KEY,
                        user_id text
                    );
                    """
                )
            conn.commit()

    @classmethod
    def tearDownClass(cls) -> None:
        import subprocess

        subprocess.run(
            [str(cls.binary / "pg_ctl"), "-D", str(cls.data), "stop", "-m", "fast"],
            check=False,
            capture_output=True,
            text=True,
        )
        cls.tmp.cleanup()

    def setUp(self) -> None:
        with psycopg.connect(self.dsn) as conn:  # type: ignore[union-attr]
            with conn.cursor() as cur:
                cur.execute(
                    "TRUNCATE agent_sessions, session_messages, session_message_blocks, "
                    "session_checkpoints, memories RESTART IDENTITY"
                )
                cur.execute(
                    "INSERT INTO agent_sessions (id, user_id, title) VALUES "
                    "('s1', 'u1', '旧会话'), ('s2', 'u2', '')"
                )
                cur.execute(
                    "INSERT INTO session_messages (id, user_id, session_id, role, content, blocks) "
                    "VALUES (1, 'u1', 's1', 'user', '你好', %s::jsonb), "
                    "(2, 'u1', 's1', 'assistant', '结果', %s::jsonb), "
                    "(3, 'u1', 's1', 'assistant', '坏块', %s::jsonb), "
                    "(4, 'u2', 's2', 'user', 'staged', '[]'::jsonb)",
                    (
                        json.dumps([]),
                        json.dumps(SAMPLE),
                        json.dumps([{"type": "nope"}]),
                    ),
                )
                # A block that exists only in the staging table is claimed via message_id.
                cur.execute(
                    "INSERT INTO session_message_blocks (message_id, user_id, session_id, block) "
                    "VALUES (4, 'u2', 's2', %s::jsonb)",
                    (json.dumps({"type": "image", "image_url": "https://example.com/staged.png"}),),
                )
                cur.execute("INSERT INTO session_checkpoints (user_id, session_id) VALUES ('u1', 's1')")
                cur.execute("INSERT INTO memories (user_id) VALUES ('u1'), ('u2'), ('u1')")
            conn.commit()

    def test_the_source_reads_messages_and_staged_blocks(self) -> None:
        source = PostgresLegacySource(self.dsn)
        sessions = source.sessions()
        self.assertEqual([session.id for session in sessions], ["s1", "s2"])
        self.assertEqual([len(session.messages) for session in sessions], [3, 1])
        self.assertEqual(sessions[0].messages[1].blocks, SAMPLE)
        self.assertEqual(
            sessions[1].messages[0].blocks,
            [{"type": "image", "image_url": "https://example.com/staged.png"}],
        )
        counts = source.memory_counts()
        self.assertEqual(counts["session_checkpoints"], 1)
        self.assertEqual(counts["memories"], 3)

    def test_migrate_against_postgres_source_writes_cards_and_keeps_sources(self) -> None:
        source = PostgresLegacySource(self.dsn)
        before = source.memory_counts()
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteChannelStore(Path(tmp) / "channels.sqlite3")
            report = migrate(source, store)
            self.assertTrue(report.invariance_ok, report.invariance)
            self.assertEqual(report.sessions, 2)
            self.assertEqual(report.messages, 4)
            self.assertEqual(report.blocks_total, 6)
            self.assertEqual(report.blocks_converted, 5)
            self.assertEqual(report.failure_types, {"nope": 1})
            channels = store.list("u1")
            self.assertEqual([channel.id for channel in channels], ["s1"])
            messages = store.messages("s1", "u1", 10)
            cards = json.loads(messages[1].views)
            self.assertEqual([card["kind"] for card in cards], ["table", "chart", "image", "form"])
            self.assertEqual(messages[2].views, "")
            staged = json.loads(store.messages("s2", "u2", 10)[0].views)
            self.assertEqual(staged[0]["src"], "https://example.com/staged.png")
        after = PostgresLegacySource(self.dsn).memory_counts()
        self.assertEqual(before, after)

    def test_cli_dry_run_counts_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "channels.sqlite3"
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["--dsn", self.dsn, "--sqlite", str(path), "--dry-run", "--json"])
            self.assertEqual(code, 0)
            data = json.loads(out.getvalue())
            self.assertTrue(data["dry_run"])
            self.assertEqual(data["blocks"]["total"], 6)
            self.assertEqual(data["blocks"]["failure_types"], {"nope": 1})
            self.assertFalse(path.exists(), "--dry-run must not create the target store")


if __name__ == "__main__":
    unittest.main()
