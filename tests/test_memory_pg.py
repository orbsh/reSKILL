"""Real PostgreSQL integration for the ported memory_pg extension.

The cluster is a throwaway `initdb` directory; the test drives two real turns through
`ReskillModel` + the engine, the way `test_memory_integration.py` does with a fake handle,
but with the PostgreSQL extension registered. It asserts the authenticated user's user and
assistant messages land in `session_messages`, the second turn's request sees the first
turn's context, and a model with no user writes nothing (anonymous cannot reach memory).
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - optional test dependency
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]

from reskill.core.config import LLMConfig
from reskill.core.engine import create_agent
from reskill.model import ReskillModel, Turn
from tests.harness import fresh_app, register


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _postgres_bin() -> tuple[Path, Path | None] | None:
    initdb = shutil.which("initdb")
    if not initdb:
        return None
    binary = Path(initdb).resolve()
    share = binary.parent.parent / "share" / "postgresql"
    return binary.parent, share if (share / "postgres.bki").is_file() else None


class FakeClient:
    """Answers one streamed chunk set and records every request it saw."""

    def __init__(self, seen: list[dict[str, Any]], reply: str) -> None:
        self.seen = seen
        self._reply = reply
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs: Any) -> list[Any]:
        self.seen.append(kwargs)
        text = SimpleNamespace(content=self._reply, tool_calls=None, reasoning_content="")
        stop = SimpleNamespace(content=None, tool_calls=None, reasoning_content="")
        return [
            SimpleNamespace(choices=[SimpleNamespace(delta=text, finish_reason=None)]),
            SimpleNamespace(choices=[SimpleNamespace(delta=stop, finish_reason="stop")]),
        ]


@unittest.skipUnless(psycopg is not None and _postgres_bin() is not None, "needs psycopg and postgres")
class TestMemoryPgIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        binary, share = _postgres_bin()  # type: ignore[misc]
        cls.port = _free_port()
        cls.binary = binary
        cls.data = root / "data"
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
                    CREATE TABLE session_messages (
                        id bigserial PRIMARY KEY,
                        user_id text NOT NULL,
                        session_id text NOT NULL,
                        role text NOT NULL,
                        content text NOT NULL,
                        checkpoint_id text,
                        blocks jsonb,
                        blocks_truncated boolean DEFAULT false,
                        created_at timestamptz DEFAULT now(),
                        deleted_at timestamptz
                    );
                    CREATE TABLE session_checkpoints (
                        id bigserial PRIMARY KEY,
                        user_id text NOT NULL,
                        session_id text NOT NULL,
                        checkpoint_index integer NOT NULL,
                        summary text NOT NULL,
                        message_count integer NOT NULL,
                        created_at timestamptz DEFAULT now(),
                        deleted_at timestamptz
                    );
                    """
                )
            conn.commit()

    @classmethod
    def tearDownClass(cls) -> None:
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
                cur.execute("TRUNCATE session_messages, session_checkpoints RESTART IDENTITY")
            conn.commit()

    def _register(self, *, enabled: bool = True) -> Any:
        app = fresh_app()
        register(
            app,
            "memory_pg",
            config={
                "enabled": enabled,
                "host": "127.0.0.1",
                "port": self.port,
                "username": "postgres",
                "password": "",
                "database": "postgres",
            },
        )
        return app

    def _model(
        self,
        app: Any,
        seen: list[dict[str, Any]],
        reply: str,
        *,
        user_id: str | None = "u1",
        session_id: str | None = "s1",
    ) -> ReskillModel:
        def factory(**kwargs: Any) -> Any:
            agent = create_agent(**kwargs)
            agent._client = FakeClient(seen, reply)
            return agent

        return ReskillModel(
            user_id=user_id,
            session_id=session_id,
            llm=LLMConfig(model="test-model", api_key="test"),
            hooks=app.hooks,
            include_history=False,
            factory=factory,
        )

    def _reply(self, model: ReskillModel, text: str) -> list[str]:
        async def scenario() -> list[str]:
            return [chunk async for chunk in model.reply([Turn("user", text)])]

        return asyncio.run(scenario())

    def _rows(self) -> list[dict[str, Any]]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:  # type: ignore[arg-type]
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT role, content, blocks FROM session_messages "
                    "WHERE user_id = 'u1' AND session_id = 's1' AND deleted_at IS NULL ORDER BY id"
                )
                return list(cur.fetchall())

    def test_a_multi_turn_conversation_reaches_memory_pg(self) -> None:
        app = self._register()
        seen1: list[dict[str, Any]] = []
        first = self._model(app, seen1, "记下了，Alice")
        self.assertEqual(self._reply(first, "我叫 Alice，记住我喜欢苹果"), ["记下了，Alice"])
        rows = self._rows()
        self.assertEqual(
            [(row["role"], row["content"]) for row in rows],
            [("user", "我叫 Alice，记住我喜欢苹果"), ("assistant", "记下了，Alice")],
        )

        seen2: list[dict[str, Any]] = []
        second = self._model(app, seen2, "你叫 Alice，喜欢苹果")
        self.assertEqual(self._reply(second, "我叫什么？"), ["你叫 Alice，喜欢苹果"])
        contents = [message["content"] for message in seen2[0]["messages"]]
        self.assertTrue(
            any("我叫 Alice，记住我喜欢苹果" in text for text in contents if isinstance(text, str)),
            "the second turn must see the first turn stored in PostgreSQL",
        )
        self.assertTrue(
            any("记下了，Alice" in text for text in contents if isinstance(text, str)),
            "the second turn must see the assistant reply stored in PostgreSQL",
        )
        rows = self._rows()
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[2]["content"], "我叫什么？")
        self.assertEqual(rows[3]["content"], "你叫 Alice，喜欢苹果")

    def test_no_user_writes_no_rows(self) -> None:
        app = self._register()
        seen: list[dict[str, Any]] = []
        anonymous = self._model(app, seen, "不该写", user_id=None, session_id=None)
        self.assertEqual(self._reply(anonymous, "匿名消息"), ["不该写"])
        self.assertEqual(self._rows(), [])

    def test_disabled_extension_writes_no_rows(self) -> None:
        app = self._register(enabled=False)
        seen: list[dict[str, Any]] = []
        model = self._model(app, seen, "禁用")
        self.assertEqual(self._reply(model, "你好"), ["禁用"])
        self.assertEqual(self._rows(), [])


if __name__ == "__main__":
    unittest.main()
