"""记忆管理器 - 核心组件

提供记忆的存储、混合检索（pgvector 余弦 + pdb.bm25 全文 + RRF）、删除和列表功能。
写入侧 embedding 由 plpython3u 触发器自动计算；查询向量由 fn_embed_query() 在 PG 内部计算。
"""
import json
import logging

from ..storage import PostgresStorage
from .models import Memory, MemoryCategory

logger = logging.getLogger("skillforge.memory")


class MemoryManager(PostgresStorage):
    """记忆管理器 - 管理用户的长期记忆

    支持：
    - 主动存储：Agent 显式调用 store()
    - 混合检索：DISKANN 向量 + FULLTEXT BM25 + RRF 融合
    - 删除和列表：forget() / list_all()
    - 统计：get_stats()
    """

    MEMORIES_TABLE = "memories"

    def __init__(
        self,
        addr: str | None = None,   # None：用 host/port 坐标参数；非 None：走 SurrealDB 兼容 addr
        username: str = "root",
        password: str = "root",
        namespace: str = "test",
        db: str | None = None,
        user_id: str = "",
        **kwargs,  # 透传 host/port/database 等 PostgresStorage 参数
    ):
        super().__init__(
            addr=addr,
            username=username,
            password=password,
            namespace=namespace,
            db=db,
            table=self.MEMORIES_TABLE,
            **kwargs,
        )
        self.user_id = user_id

    def store(
        self,
        content: str,
        category: str = "fact",
        importance: int = 3,
        tags: list[str] | None = None,
        source_session: str | None = None,
        source_turn_start: int | None = None,
        source_turn_end: int | None = None,
    ) -> str:
        """存储一条记忆，embedding 由数据库触发器自动生成

        Args:
            content: 记忆内容（一句话）
            category: 类别 (preference | fact | decision | context)
            importance: 重要程度 1-5（5=关键决策，1=闲聊细节）
            tags: 关键词标签列表
            source_session: 来源会话 ID
            source_turn_start: 来源起始轮次
            source_turn_end: 来源结束轮次

        Returns:
            新创建的记忆 ID
        """
        tags = tags or []
        # 验证 category
        try:
            MemoryCategory(category)
        except ValueError:
            raise ValueError(f"Invalid category '{category}'. Must be one of: {[c.value for c in MemoryCategory]}")

        # embedding 由 plpython3u 触发器在 INSERT 时对 content 自动计算；这里不写 embedding 列
        sql = f"""
            INSERT INTO {self._table}
                (user_id, content, category, importance, tags,
                 source_session, source_turn_start, source_turn_end)
            VALUES (%(user_id)s, %(content)s, %(category)s, %(importance)s,
                    %(tags)s::jsonb, %(source_session)s, %(source_turn_start)s, %(source_turn_end)s)
            RETURNING id;
        """
        result = self._execute_sql(sql, {
            "user_id": self.user_id,
            "content": content,
            "category": category,
            "importance": importance,
            "tags": json.dumps(tags, ensure_ascii=False),
            "source_session": source_session or None,
            "source_turn_start": source_turn_start or None,
            "source_turn_end": source_turn_end or None,
        })

        if result and isinstance(result, list) and len(result) > 0:
            memory_id = result[0].get("id", "")
            logger.info(f"Stored memory {memory_id} for user {self.user_id}")
            return memory_id
        raise RuntimeError("Failed to store memory")

    def search(self, query: str, top_k: int = 5) -> list[Memory]:
        """混合检索：pgvector 余弦向量 + pdb.bm25 全文 + RRF 融合（单次 SQL）

        查询向量由 PL/Python fn_embed_query() 在 PG 内部计算（从 config 表读 API Key），
        后端不发 HTTP，整个检索只有一次 PG 往返。
        fn_embed_query 返回 NULL（未配置 Key / 接口失败）时 vector 分支自为空 → 纯全文检索（不阻断）。

        Args:
            query: 搜索关键词或语义描述
            top_k: 返回条数

        Returns:
            按相关性排序的记忆列表
        """
        sql = f"""
            WITH
            qv AS (SELECT fn_embed_query(%(q)s)::vector AS v),
            text AS (
                SELECT id, RANK() OVER (ORDER BY pdb.score(id) DESC, id) AS rank
                FROM {self._table}
                WHERE user_id = %(uid)s AND content @@@ %(q)s
            ),
            vector AS (
                SELECT id, RANK() OVER (ORDER BY embedding <=> qv.v, id) AS rank
                FROM {self._table}, qv
                WHERE user_id = %(uid)s AND embedding IS NOT NULL AND qv.v IS NOT NULL
                ORDER BY embedding <=> qv.v
                LIMIT 30
            ),
            fused AS (
                SELECT id, 1.0 / (60 + rank) AS w FROM text
                UNION ALL
                SELECT id, 1.0 / (60 + rank) AS w FROM vector
            )
            SELECT {self._table}.id, {self._table}.user_id, {self._table}.content,
                   {self._table}.category, {self._table}.importance, {self._table}.tags,
                   {self._table}.source_session, {self._table}.source_turn_start,
                   {self._table}.source_turn_end, {self._table}.created_at, {self._table}.updated_at,
                   SUM(fused.w) AS score,
                   (SELECT (qv.v IS NOT NULL) FROM qv) AS has_qvec
            FROM fused
            JOIN {self._table} ON {self._table}.id = fused.id
            CROSS JOIN qv
            GROUP BY {self._table}.id
            ORDER BY score DESC
            LIMIT %(top_k)s;
        """
        result = self._execute_sql(sql, {"uid": self.user_id, "q": query, "top_k": top_k})

        if not result or not isinstance(result, list):
            return []

        memories = []
        mode = "hybrid" if (result and result[0].get("has_qvec")) else "fulltext"
        for item in result:
            item.pop("has_qvec", None)
            m = Memory.model_validate(item)
            m.search_mode = mode
            memories.append(m)
        return memories

    def forget(self, memory_id: str) -> bool:
        """删除一条记忆

        Args:
            memory_id: 记忆 ID（bigserial 数字主键，字符串时尝试转 int）

        Returns:
            是否删除成功
        """
        # Postgres 下 id 是 bigserial 数字主键（不再是 record id 字符串）
        self._execute_sql(
            f"DELETE FROM {self._table} WHERE id = %(id)s AND user_id = %(uid)s RETURNING id;",
            {"id": int(memory_id), "uid": self.user_id},
        )
        logger.info(f"Deleted memory {memory_id} for user {self.user_id}")
        return True

    def list_all(self, category: str | None = None, limit: int = 100) -> list[Memory]:
        """列出用户的所有记忆

        Args:
            category: 可选按类别筛选
            limit: 最大返回条数

        Returns:
            记忆列表，按 created_at 降序
        """
        if category:
            sql = f"""
                SELECT * FROM {self._table}
                WHERE user_id = %(uid)s AND category = %(cat)s
                ORDER BY created_at DESC LIMIT %(limit)s;
            """
            result = self._execute_sql(sql, {
                "uid": self.user_id, "cat": category, "limit": limit,
            })
        else:
            sql = f"""
                SELECT * FROM {self._table}
                WHERE user_id = %(uid)s
                ORDER BY created_at DESC LIMIT %(limit)s;
            """
            result = self._execute_sql(sql, {
                "uid": self.user_id, "limit": limit,
            })

        if not result or not isinstance(result, list):
            return []

        return [Memory.model_validate(item) for item in result]

    def get_stats(self) -> dict:
        """获取当前用户的记忆统计信息（单次查询，1RTT）。"""
        # 单次 CTE 聚合：total + avg_importance + category 分组计数一次返回
        sql = f"""
            WITH agg AS (
                SELECT count(*) AS total,
                       COALESCE(AVG(importance), 0) AS avg_importance
                FROM {self._table} WHERE user_id = %(uid)s
            ),
            cat AS (
                SELECT category, count(*) AS count
                FROM {self._table} WHERE user_id = %(uid)s
                GROUP BY category
            )
            SELECT
                (SELECT total FROM agg) AS total,
                (SELECT avg_importance FROM agg) AS avg_importance,
                COALESCE(jsonb_agg(jsonb_build_object('category', category, 'count', count)), '[]'::jsonb) AS categories;
        """
        result = self._execute_sql(sql, {"uid": self.user_id})

        total = 0
        avg_importance = 0.0
        by_category = {}
        if result and isinstance(result, list) and len(result) > 0:
            row = result[0]
            total = row.get("total", 0) or 0
            avg_importance = round(row.get("avg_importance", 0) or 0, 2)
            for item in (row.get("categories") or []):
                by_category[item.get("category", "unknown")] = item.get("count", 0)

        return {
            "user_id": self.user_id,
            "total": total,
            "by_category": by_category,
            "avg_importance": avg_importance,
        }
