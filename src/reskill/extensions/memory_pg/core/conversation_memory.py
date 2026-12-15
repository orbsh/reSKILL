"""工作记忆 - Prefix Checkpoint

实现 Surface 层的 Prefix Checkpoint 机制：
- session_messages 表：追加写入，每条消息独立存储
- session_checkpoints 表：压缩后固定快照，不可变（前缀）

核心流程：
  消息追加 → 标记需要压缩 → 下一个 agent turn 通过 tool call 触发压缩
  压缩由 agent 的正常 turn 完成（Prefix Checkpoint），不单独调 LLM。

对外接口（agent 适配层调用）：
  push_user_message()   → 缓冲用户消息（未写入 DB）
  get_context()         → 返回上下文（checkpoint + DB 消息 + pending + 尾提示词）
  write_assistant_message() → 写入所有 pending 消息到 DB（先 user 后 assistant）
"""
import logging
import threading
from datetime import UTC, datetime

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from ..storage import PostgresStorage
from .chat_blocks import (
    BLOCKS_TABLE,
    ensure_chat_block_schema,
    truncate_blocks,
)

logger = logging.getLogger("skillforge.memory.working")
COMPRESSION_PROMPT = (
    "先回答用户的问题，然后调用 memory_checkpoint(user_id, summary) "
    "将以上对话压缩为摘要。summary 应概括这段对话的核心内容和关键结论，不超过 200 字。"
)


class SessionMessage(BaseModel):
    user_id: str
    session_id: str
    role: str
    content: str
    checkpoint_id: str | None = None  # 只在被压缩的最后一条消息上设置
    created_at: datetime = datetime.now(UTC)


class Checkpoint(BaseModel):
    user_id: str
    session_id: str
    checkpoint_index: int
    summary: str
    message_count: int
    created_at: datetime = datetime.now(UTC)


class ConversationMemory(PostgresStorage):
    """工作记忆管理器 — Prefix Checkpoint

    消息追加时标记需要压缩，实际压缩由 agent 通过 tool call 触发。
    checkpoint 不可变，可永久缓存。

    对外接口：
      push_user_message(session_id, content)  → 缓冲用户消息
      get_context(session_id)                 → 完整上下文（含压缩 prompt）
      write_assistant_message(session_id, content) → 写入 pending 消息到 DB
    """

    MESSAGES_TABLE = "session_messages"
    CHECKPOINTS_TABLE = "session_checkpoints"
    BLOCKS_TABLE = BLOCKS_TABLE

    COMPRESSION_PROMPT = COMPRESSION_PROMPT

    def __init__(
        self,
        addr: str | None = None,
        username: str = "root",
        password: str = "root",
        namespace: str = "test",
        db: str | None = None,
        user_id: str = "",
        checkpoint_threshold: int = 100,
        **kwargs,  # 透传 host/port/database 等 PostgresStorage 参数
    ):
        super().__init__(
            addr=addr,
            username=username,
            password=password,
            namespace=namespace,
            db=db,
            table=self.MESSAGES_TABLE,
            **kwargs,
        )
        self.checkpoint_threshold = checkpoint_threshold
        self.user_id = user_id
        # 进程级缓冲：session_id → [user_msg1, user_msg2, ...]
        self._pending_user_input: dict[str, list[str]] = {}
        # 同一 turn 可能由 engine 和取消/错误兜底各写一次；按 turn_id 去重。
        self._write_lock = threading.Lock()
        self._completed_turns: set[str] = set()

    # ─── 对外接口 ───

    def push_user_message(self, session_id: str, content: str):
        """缓冲用户消息（未写入 DB），等待 get_context() 时一并处理"""
        if session_id not in self._pending_user_input:
            self._pending_user_input[session_id] = []
        self._pending_user_input[session_id].append(content)

    def pop_user_messages(self, session_id: str) -> list[str]:
        """取出并清空缓冲的用户消息"""
        return self._pending_user_input.pop(session_id, [])

    def drop_pending(self, session_id: str) -> None:
        """丢弃某会话未落库的用户消息（切换会话时用，不返回内容）。"""
        self._pending_user_input.pop(session_id, None)

    def get_context(self, session_id: str) -> list[dict]:
        """获取完整上下文：checkpoint + DB 消息 + pending 用户消息 + 尾提示词（阈值时）

        1. 从 DB 读取 checkpoint + 增量消息 + 消息计数（1RTT）
        2. 追加 pending 的用户消息（尚未写入 DB）
        3. 检查压缩阈值，达到时追加尾提示词
        """
        # 1. checkpoint + DB 增量消息 + count（单次查询）
        messages, msg_count = self._read_context_from_db(session_id)

        # 2. 追加 pending 用户消息
        pending = self._pending_user_input.get(session_id, [])
        for msg in pending:
            messages.append({"role": "user", "content": msg})

        # 3. 检查压缩阈值，追加尾提示词
        if pending and msg_count >= self.checkpoint_threshold:
            last_user = pending[-1]
            prompt = f"用户说：{last_user}\n{self.COMPRESSION_PROMPT}"
            messages.append({"role": "system", "content": prompt})

        return messages

    def write_assistant_message(
        self,
        session_id: str,
        content: str,
        turn_id: str | None = None,
    ):
        """写入消息到 DB（先 user 后 assistant），并清空 pending。

        ``turn_id`` 用于把本轮暂存的图表/表格/图片/表单块认领到这条 assistant
        消息，同时保证同一轮不会重复写入（engine 完成与取消兜底可能竞争）。
        """
        with self._write_lock:
            if turn_id and turn_id in self._completed_turns:
                return

            pending = self._pending_user_input.pop(session_id, [])
            try:
                self._write_turn_to_db(session_id, pending, content, turn_id)
            except Exception as e:  # noqa: BLE001 - 结构化块写入失败时退回纯文本落库
                logger.warning(
                    "chat-blocks-write-error",
                    extra={
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "error": str(e),
                    },
                )
                for msg in pending:
                    self._append_to_db(session_id, "user", msg)
                self._append_to_db(session_id, "assistant", content)

            if turn_id:
                if len(self._completed_turns) >= 1000:
                    self._completed_turns.clear()
                self._completed_turns.add(turn_id)

    def _write_turn_to_db(
        self,
        session_id: str,
        pending: list[str],
        content: str,
        turn_id: str | None,
    ) -> None:
        """同一事务写 user/assistant，并把本轮暂存块的 message_id 设为 assistant.id。"""
        ensure_chat_block_schema(self._conninfo)

        with psycopg.connect(self._conninfo, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                for msg in pending:
                    cur.execute(
                        f"""
                        INSERT INTO {self.MESSAGES_TABLE} (user_id, session_id, role, content)
                        VALUES (%(user_id)s, %(session_id)s, 'user', %(content)s);
                        """,
                        {
                            "user_id": self.user_id,
                            "session_id": session_id,
                            "content": msg,
                        },
                    )

                params = {
                    "user_id": self.user_id,
                    "session_id": session_id,
                    "turn_id": turn_id,
                }
                if turn_id:
                    # 兼容尚未注入 turn_id 的旧技能：只额外认领 turn_id 为空的块。
                    cur.execute(
                        f"""
                        SELECT id, block
                        FROM {self.BLOCKS_TABLE}
                        WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                          AND deleted_at IS NULL AND message_id IS NULL
                          AND (turn_id = %(turn_id)s OR turn_id IS NULL)
                        ORDER BY id
                        FOR UPDATE;
                        """,
                        params,
                    )
                else:
                    cur.execute(
                        f"""
                        SELECT id, block
                        FROM {self.BLOCKS_TABLE}
                        WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                          AND deleted_at IS NULL AND message_id IS NULL
                        ORDER BY id
                        FOR UPDATE;
                        """,
                        params,
                    )
                block_rows = cur.fetchall()
                blocks, blocks_truncated = truncate_blocks(
                    [row["block"] for row in block_rows]
                )

                cur.execute(
                    f"""
                    INSERT INTO {self.MESSAGES_TABLE}
                        (user_id, session_id, role, content, blocks, blocks_truncated)
                    VALUES
                        (%(user_id)s, %(session_id)s, 'assistant', %(content)s,
                         %(blocks)s, %(blocks_truncated)s)
                    RETURNING id, created_at;
                    """,
                    {
                        "user_id": self.user_id,
                        "session_id": session_id,
                        "content": content,
                        "blocks": Jsonb(blocks),
                        "blocks_truncated": blocks_truncated,
                    },
                )
                assistant = cur.fetchone()

                if block_rows and assistant is not None:
                    cur.execute(
                        f"""
                        UPDATE {self.BLOCKS_TABLE}
                        SET message_id = %(message_id)s
                        WHERE id = ANY(%(ids)s);
                        """,
                        {
                            "message_id": assistant["id"],
                            "ids": [row["id"] for row in block_rows],
                        },
                    )
            conn.commit()

    # ─── 内部方法 ───

    def _append_to_db(self, session_id: str, role: str, content: str) -> str:
        """追加一条消息到 DB，返回 created_at"""
        sql = f"""
            INSERT INTO {self.MESSAGES_TABLE} (user_id, session_id, role, content)
            VALUES (%(user_id)s, %(session_id)s, %(role)s, %(content)s)
            RETURNING id, created_at;
        """
        result = self._execute_sql(sql, {
            "user_id": self.user_id,
            "session_id": session_id,
            "role": role,
            "content": content,
        })
        if result and isinstance(result, list) and len(result) > 0:
            return result[0].get("created_at", "")
        return ""

    def _read_context_from_db(self, session_id: str) -> tuple[list[dict], int]:
        """从 DB 读取 checkpoint + 增量消息 + 消息计数（单次查询，1RTT）。

        Returns:
            (messages, msg_count)
        """
        sql = f"""
            WITH ckpt AS (
                SELECT summary
                FROM {self.CHECKPOINTS_TABLE}
                WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                  AND deleted_at IS NULL
                ORDER BY checkpoint_index DESC LIMIT 1
            ),
            msgs AS (
                SELECT role, content, created_at
                FROM {self.MESSAGES_TABLE}
                WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                  AND deleted_at IS NULL
                ORDER BY created_at ASC
            ),
            cnt AS (
                SELECT count(*)::int AS n FROM msgs
            )
            SELECT
                (SELECT summary FROM ckpt) AS ckpt_summary,
                (SELECT n FROM cnt) AS msg_count,
                COALESCE(jsonb_agg(jsonb_build_object('role', role, 'content', content, 'created_at', created_at) ORDER BY created_at), '[]'::jsonb) AS messages
            FROM msgs;
        """
        result = self._execute_sql(sql, {
            "user_id": self.user_id, "session_id": session_id,
        })

        messages: list[dict] = []
        msg_count = 0
        if result and isinstance(result, list) and len(result) > 0:
            row = result[0]
            msg_count = row.get("msg_count", 0) or 0
            ckpt_summary = row.get("ckpt_summary")
            if ckpt_summary:
                messages.append({"role": "system", "content": f"[历史摘要]\n{ckpt_summary}"})
            for m in (row.get("messages") or []):
                messages.append({"role": m.get("role", ""), "content": m.get("content", "")})

        return messages, msg_count

    def needs_compression(self, session_id: str) -> bool:
        """检查该 session 是否需要压缩"""
        result = self._execute_sql(
            f"SELECT count(*) AS result FROM {self.MESSAGES_TABLE} "
            "WHERE user_id = %(user_id)s AND session_id = %(session_id)s "
            "AND deleted_at IS NULL;",
            {"user_id": self.user_id, "session_id": session_id},
        )
        count = 0
        if result and isinstance(result, list) and len(result) > 0:
            count = result[0].get("result", 0) if isinstance(result[0], dict) else 0
        return count >= self.checkpoint_threshold

    def get_messages_range(
        self, session_id: str, up_to_time: datetime | None = None
    ) -> list[SessionMessage]:
        """获取消息列表。up_to_time=None 时返回全部消息。"""
        if up_to_time is not None:
            sql = f"""
                SELECT * FROM {self.MESSAGES_TABLE}
                WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                  AND deleted_at IS NULL AND created_at <= %(up_to_time)s
                ORDER BY created_at ASC;
            """
            result = self._execute_sql(sql, {
                "user_id": self.user_id,
                "session_id": session_id,
                "up_to_time": up_to_time,
            })
        else:
            sql = f"""
                SELECT * FROM {self.MESSAGES_TABLE}
                WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                  AND deleted_at IS NULL
                ORDER BY created_at ASC;
            """
            result = self._execute_sql(sql, {"user_id": self.user_id, "session_id": session_id})
        if not result or not isinstance(result, list):
            return []

        return [SessionMessage.model_validate(r) for r in result]

    def compress_and_checkpoint(
        self, session_id: str, up_to_time: datetime, summary: str
    ) -> Checkpoint | None:
        """压缩消息为 checkpoint

        Args:
            session_id: 会话 ID
            up_to_time: 截止时间（该时间及之前的消息被压缩）
            summary: 对话摘要（由 LLM 生成）

        单次 CTE：取消息计数 + MAX(checkpoint_index)+1 + INSERT checkpoint（1RTT）。
        """
        # 单次查询：消息计数 + next checkpoint_index + INSERT + RETURNING
        sql = f"""
            WITH msg_cnt AS (
                SELECT count(*)::int AS n
                FROM {self.MESSAGES_TABLE}
                WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                  AND deleted_at IS NULL AND created_at <= %(up_to_time)s
            ),
            max_idx AS (
                SELECT COALESCE(MAX(checkpoint_index), 0) AS m
                FROM {self.CHECKPOINTS_TABLE}
                WHERE user_id = %(user_id)s AND session_id = %(session_id)s
                  AND deleted_at IS NULL
            ),
            ins AS (
                INSERT INTO {self.CHECKPOINTS_TABLE}
                    (user_id, session_id, checkpoint_index, summary, message_count)
                SELECT %(user_id)s, %(session_id)s,
                       (SELECT m FROM max_idx) + 1,
                       %(summary)s,
                       (SELECT n FROM msg_cnt)
                RETURNING user_id, session_id, checkpoint_index, summary, message_count, created_at
            )
            SELECT * FROM ins;
        """
        result = self._execute_sql(sql, {
            "user_id": self.user_id,
            "session_id": session_id,
            "up_to_time": up_to_time,
            "summary": summary,
        })

        # msg_cnt=0 → 无消息可压缩
        # 但 INSERT 仍会执行（message_count=0）；需额外判断
        # 用 up_to_time 有消息作为前置条件
        # 简化：检查 result 非空即可
        if result and isinstance(result, list) and len(result) > 0:
            ckpt_data = result[0]
            # message_count=0 说明无消息被压缩
            if ckpt_data.get("message_count", 0) == 0:
                return None
            logger.info(
                f"Checkpoint created: session={session_id}, "
                f"index={ckpt_data.get('checkpoint_index')}, messages={ckpt_data.get('message_count')}"
            )
            return Checkpoint.model_validate(ckpt_data)

        return None

    def search_checkpoints(self, query: str, limit: int = 5) -> list[dict]:
        """混合检索 checkpoint：pgvector 余弦向量 + pdb.bm25 全文 + RRF 融合（单次 SQL）

        查询向量由 PL/Python fn_embed_query() 在 PG 内部计算（从 config 表读 API Key），
        后端不发 HTTP；fn_embed_query 返回 NULL 时 vector 分支自为空 → 纯全文检索。

        跨 session 检索，只按 user_id 过滤。供 memory_tools.search_checkpoints() 调用。
        """
        sql = f"""
            WITH
            qv AS (SELECT fn_embed_query(%(query)s)::vector AS v),
            text AS (
                SELECT session_id, checkpoint_index, summary, created_at,
                       RANK() OVER (ORDER BY pdb.score(id) DESC, id) AS rank, id
                FROM {self.CHECKPOINTS_TABLE}
                WHERE user_id = %(user_id)s AND deleted_at IS NULL
                  AND summary @@@ %(query)s
            ),
            vector AS (
                SELECT session_id, checkpoint_index, summary, created_at,
                       RANK() OVER (ORDER BY embedding <=> qv.v, id) AS rank, id
                FROM {self.CHECKPOINTS_TABLE}, qv
                WHERE user_id = %(user_id)s AND deleted_at IS NULL
                  AND embedding IS NOT NULL AND qv.v IS NOT NULL
                ORDER BY embedding <=> qv.v
                LIMIT 20
            ),
            fused AS (
                SELECT id, 1.0 / (40 + rank) AS w FROM text
                UNION ALL
                SELECT id, 1.0 / (40 + rank) AS w FROM vector
            )
            SELECT {self.CHECKPOINTS_TABLE}.session_id, {self.CHECKPOINTS_TABLE}.checkpoint_index,
                   {self.CHECKPOINTS_TABLE}.summary, {self.CHECKPOINTS_TABLE}.created_at,
                   SUM(fused.w) AS score, {self.CHECKPOINTS_TABLE}.id AS id,
                   (SELECT (qv.v IS NOT NULL) FROM qv) AS has_qvec
            FROM fused
            JOIN {self.CHECKPOINTS_TABLE} ON {self.CHECKPOINTS_TABLE}.id = fused.id
            CROSS JOIN qv
            GROUP BY {self.CHECKPOINTS_TABLE}.id
            ORDER BY score DESC
            LIMIT %(limit)s;
        """
        result = self._execute_sql(sql, {"user_id": self.user_id, "query": query, "limit": limit})
        if not result or not isinstance(result, list):
            return []
        mode = "hybrid" if (result and result[0].get("has_qvec")) else "fulltext"
        for row in result:
            row.pop("has_qvec", None)
            row["search_mode"] = mode
        return result[:limit]

    def get_history(self, limit: int = 1000) -> list[dict]:
        """获取当前用户的聊天历史记录"""
        sql = (
            f"SELECT role, created_at, content, session_id "
            f"FROM {self.MESSAGES_TABLE} "
            f"WHERE user_id = %(user_id)s "
            f"AND deleted_at IS NULL "
            f"ORDER BY created_at "
            f"LIMIT %(limit)s"
        )
        result = self._execute_sql(sql, {"user_id": self.user_id, "limit": limit})
        if not result or not isinstance(result, list):
            return []
        return result
