"""PostgreSQL 存储基类 - 提供通用的连接和 SQL 执行功能。

SurrealDBStorage 的 PostgreSQL 对等实现（迁移见 docs/plans/2026-08-19-surrealdb-to-postgres.md）。
接口与 SurrealDBStorage 对齐：`_execute_sql(sql, vars)`，上层 Manager 无感替换。

构造签名兼容 SurrealDBStorage：可传 conninfo / dsn，也可传
`host/port/database/user/password`（SurrealDB 的 addr/username/password/database 语义）。
Manager 的 `super().__init__(user_id=..., addr=..., username=..., ...)` 即可直接工作。

SQL 参数约定：vars 为 dict，SQL 内用 psycopg3 命名参数 `%(name)s`。
`_execute_sql` 每个调用新开短连接（fastapi server 场景单次 SQL 廉价），无连接池（简化 + 够用）。
"""
from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row


def make_conninfo(*args: Any, **kwargs: Any) -> str:
    """构造 psycopg conninfo 字符串。

    强制 client_encoding=utf8：保证中文等 UTF8 字符以 str 返回而非 bytes，
    不依赖数据库创建时的默认编码（与 SurrealDB 数据传输为 UTF8 对齐）。
    """
    kwargs.setdefault("client_encoding", "utf8")
    return psycopg.conninfo.make_conninfo(*args, **kwargs)


class PostgresStorage:
    """PostgreSQL 存储基类（psycopg3，每个调用短连接）。"""

    def __init__(
        self,
        conninfo: str | None = None,
        *,
        dsn: str | None = None,
        host: str = "localhost",
        port: int = 5432,
        database: str | None = None,
        user: str | None = None,
        password: str | None = None,
        table: str = "memories",
        # ── 兼容 SurrealDBStorage 的坐标参数 ──
        addr: str | None = None,
        db: str | None = None,
        username: str | None = None,
        namespace: str | None = None,
        **kwargs: Any,
    ):
        # 三种来源：conninfo / dsn / 分量参数（addr 里再拆 host+port 保持兼容）
        if conninfo:
            self._conninfo = conninfo
        elif dsn:
            self._conninfo = dsn
        else:
            host_, port_ = _split_addr(addr, host, port)
            self._conninfo = make_conninfo(
                host=host_, port=port_, dbname=database or db,
                user=user or username, password=password,
            )
        self._table = table

    def _execute_sql(self, sql: str, vars: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """执行 SQL（psycopg3 命名参数），返回行列表。

        兼容 SurrealDBStorage._execute_sql 的返回形态：返回 list[dict]。
        SELECT 返回结果行；INSERT/UPDATE/DELETE 无结果时返回 []。
        """
        with psycopg.connect(self._conninfo, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, vars or {})
                if cur.description is not None:
                    return cur.fetchall()
                return []

    def close(self):
        """无长连接需关闭（每次调用短连接自动释放）。"""
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _split_addr(addr: str | None, host: str, port: int) -> tuple[str, int]:
    """从 SurrealDB 风格 addr（http://host:port）解析 host/port，找不到用默认值。"""
    if not addr:
        return host, port
    bare = addr.split("://", 1)[-1]
    if ":" in bare:
        h, _, p = bare.rpartition(":")
        # 处理 addr 可能含端口
        try:
            return h or host, int(p)
        except ValueError:
            return bare, port
    return bare, port
