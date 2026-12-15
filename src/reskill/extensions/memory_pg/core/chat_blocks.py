"""聊天消息结构化块（图表 / 表格 / 图片 / 表单）。

技能通过 ``/admin/push`` 把图表、表格、AI 图片和表单单独推给前端，这些数据
不在 assistant 的 ``content`` 里。本模块负责：

1. 把实时推送帧规范成前端约定的 ``blocks`` 结构；
2. 暂存到 ``session_message_blocks``，等本轮 assistant 消息落库时原子认领；
3. 在写入消息时按 256KB 上限截断，并返回 ``blocks_truncated``。

暂存表按 ``turn_id`` 隔离。框架在每轮 LLM 开始时生成 turn_id，并通过
``CONTEXT_METADATA_TURN_ID`` 注入技能子进程，避免上一轮失败留下的块被下一轮
assistant 误认领。
"""
from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterable
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

BLOCKS_TABLE = "session_message_blocks"
MAX_BLOCKS_BYTES = 256 * 1024
_SESSION_TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

_SCHEMA_READY: set[str] = set()
_SCHEMA_LOCK = threading.Lock()


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def normalize_block(payload: Any) -> dict[str, Any] | None:
    """把实时推送 payload 转成历史消息里的 block。

    无法识别或缺少必要字段时返回 ``None``（例如普通通知、空 payload）。
    表格 payload 保持与实时帧一致，不在这里改写成二维数组。
    """
    if not isinstance(payload, dict):
        return None

    event_type = payload.get("event_type")
    block_type = payload.get("type")

    if event_type == "form" or block_type == "form":
        body = payload.get("payload")
        if not isinstance(body, dict):
            body = payload
        return {"type": "form", "payload": body}

    if block_type in ("order-analytics", "chart", "table"):
        chart_type = payload.get("chart_type")
        kind = "table" if block_type == "table" or chart_type == "table" else "chart"
        body = payload.get("payload")
        if body is None:
            body = payload.get("rows")
        if body is None:
            return None
        block: dict[str, Any] = {"type": kind, "payload": body}
        title = payload.get("title")
        if isinstance(title, str) and title:
            block["title"] = title
        return block

    if block_type in ("image-generation", "image"):
        image_url = payload.get("image_url") or payload.get("url")
        if not isinstance(image_url, str) or not image_url:
            return None
        block = {"type": "image", "image_url": image_url}
        prompt = payload.get("prompt")
        if isinstance(prompt, str) and prompt:
            block["prompt"] = prompt
        return block

    return None


def truncate_blocks(
    blocks: Iterable[Any], max_bytes: int = MAX_BLOCKS_BYTES
) -> tuple[list[Any], bool]:
    """按序列化字节数截断 blocks，返回 ``(kept, truncated)``。

    保留到达顺序，超限后丢弃后续块；单块本身超限时返回空数组并标记截断。
    """
    kept: list[Any] = []
    total = 2  # JSON 数组的 '[' + ']'
    for block in blocks:
        size = len(_json_bytes(block))
        addition = size + (1 if kept else 0)  # 逗号
        if total + addition > max_bytes:
            return kept, True
        kept.append(block)
        total += addition
    return kept, False


def ensure_chat_block_schema(conninfo: str) -> None:
    """幂等创建结构化块暂存表，并给 session_messages 补列。

    首次推送或首次落库时执行一次；``CREATE/ALTER ... IF NOT EXISTS`` 可安全
    重复执行。数据库初始化脚本也会执行同一组 DDL。
    """
    with _SCHEMA_LOCK:
        if conninfo in _SCHEMA_READY:
            return

        with psycopg.connect(conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {BLOCKS_TABLE} (
                        id          bigserial   PRIMARY KEY,
                        user_id     text        NOT NULL,
                        session_id  text        NOT NULL,
                        turn_id     text,
                        block       jsonb       NOT NULL,
                        created_at  timestamptz NOT NULL DEFAULT now(),
                        message_id  bigint,
                        deleted_at  timestamptz
                    );
                    """
                )
                cur.execute(
                    f"ALTER TABLE {BLOCKS_TABLE} ADD COLUMN IF NOT EXISTS turn_id text;"
                )
                cur.execute(
                    f"ALTER TABLE {BLOCKS_TABLE} ADD COLUMN IF NOT EXISTS message_id bigint;"
                )
                cur.execute(
                    f"ALTER TABLE {BLOCKS_TABLE} ADD COLUMN IF NOT EXISTS deleted_at timestamptz;"
                )
                cur.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS idx_{BLOCKS_TABLE}_pending
                        ON {BLOCKS_TABLE} (user_id, session_id, id)
                        WHERE message_id IS NULL AND deleted_at IS NULL;
                    """
                )
                cur.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS idx_{BLOCKS_TABLE}_turn
                        ON {BLOCKS_TABLE} (user_id, session_id, turn_id)
                        WHERE deleted_at IS NULL;
                    """
                )
                cur.execute(
                    "ALTER TABLE IF EXISTS session_messages "
                    "ADD COLUMN IF NOT EXISTS blocks jsonb NOT NULL DEFAULT '[]'::jsonb;"
                )
                cur.execute(
                    "ALTER TABLE IF EXISTS session_messages "
                    "ADD COLUMN IF NOT EXISTS blocks_truncated boolean NOT NULL DEFAULT false;"
                )
            conn.commit()

        _SCHEMA_READY.add(conninfo)


def append_chat_block(
    conninfo: str,
    *,
    user_id: str,
    session_id: str,
    turn_id: str | None,
    block: dict[str, Any],
    session_table: str = "agent_sessions",
) -> bool:
    """暂存一个结构化块；会话不存在或不属于该用户时不写入。"""
    if not user_id or not session_id or not isinstance(block, dict):
        return False
    if not _SESSION_TABLE_RE.fullmatch(session_table):
        raise ValueError("非法会话表名")

    ensure_chat_block_schema(conninfo)
    with psycopg.connect(conninfo) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s) AS name;", (session_table,))
            row = cur.fetchone()
            if not row or not row[0]:
                return False
            cur.execute(
                f"""
                INSERT INTO {BLOCKS_TABLE} (user_id, session_id, turn_id, block)
                SELECT %(user_id)s, %(session_id)s, %(turn_id)s, %(block)s
                WHERE EXISTS (
                    SELECT 1 FROM {session_table}
                    WHERE id = %(session_id)s AND user_id = %(user_id)s
                      AND deleted_at IS NULL
                )
                RETURNING id;
                """,
                {
                    "user_id": user_id,
                    "session_id": session_id,
                    "turn_id": turn_id or None,
                    "block": Jsonb(block),
                },
            )
            inserted = cur.fetchone() is not None
        conn.commit()
        return inserted
