"""任务记忆管理器 — Task List（两层表 + 惰性 gate）

设计见 docs/task-list-design.md（ADR-0005 数据中心模型）。

- `tasks`（薄）：任务级元数据（skill_name / description），归属门控键。无 `status`——任务完成由子任务派生。
- `task_items`（核心）：列表模式每条独立记录，完成判定归 DB。
- 任务态是纯数据非生命周期；gate 惰性，仅在 execute_script 触发。

id 生成：task 用 bigserial 主键 id（全局唯一，跨任务定位 item 的根）；item 用本任务内 `MAX(seq)+1` 作复合主键 `(task_id, seq)` 的 seq（每任务从 1 起、跨任务局部，Python 侧仍称 item_id）——v3 SurrealDB 的 record 主键无法手动设任意序号，故 seq 独立承载；迁 PG 后原 `id` 冗余，直接以 `(task_id, seq)` 为 PK。
完成判定归 DB：item `done` 由 `completed_at IS NONE` 派生；task 完成 = 无未完成 item（均不落表，展示层派生）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..storage.postgres import PostgresStorage


@dataclass
class TaskItem:
    id: int
    task_id: int
    content: str
    result: list[Any] = field(default_factory=list)
    completed_at: datetime | None = None

    @property
    def done(self) -> bool:
        """展示派生字段：completed_at IS NONE 的反向，不落表。"""
        return self.completed_at is not None


@dataclass
class Task:
    id: int
    user_id: str
    session_id: str
    skill_name: str
    description: str | None = None
    items: list[TaskItem] = field(default_factory=list)

    @property
    def done(self) -> bool:
        """展示派生字段：无未完成 item（含空任务）即完成，不落表。"""
        return all(it.done for it in self.items)


class TaskListManager(PostgresStorage):
    """任务列表管理器（PostgreSQL 持久化）。"""

    def __init__(self, user_id: str, session_id: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user_id = user_id
        self.session_id = session_id

    # ── 创建 ──────────────────────────────────────────────
    def create(self, skill_name: str, description: str | None = None) -> int:
        """新建任务（强制带 skill_name），返回短 task_id。

        description：任务描述（kanban 卡片主标题，可选）。
        """
        # bigserial id 由 PostgreSQL 自增；description 恒写列、值传 None 即 NULL；RETURNING id 给短 task_id
        _execute = self._execute_sql(
            "INSERT INTO tasks (user_id, session_id, skill_name, description) "
            "VALUES (%(uid)s, %(sid)s, %(sk)s, %(desc)s) "
            "RETURNING id;",
            vars={
                "uid": self.user_id, "sid": self.session_id, "sk": skill_name,
                "desc": description,
            },
        )
        # RETURNING id → [{"id": N}]
        if isinstance(_execute, list) and _execute:
            return _extract_id(_execute[0])
        return 0

    def add_item(self, task_id: int, content: str) -> int:
        """向任务追加一条 item，返回短 item_id（该任务下 max(seq)+1，从 1 起局部递增）。

        item 编号每任务局部（跨任务可重复，非全局）：查该 task 现有最大 seq 加一，seq 为复合主键 `(task_id, seq)` 之一
        （v3 SurrealDB record 主键无法手动设序号而独立承载；迁 PG 后原 `id` 冗余删除），所有操作以 `(task_id, seq)` 复合定位，天然无冲突。

        单次 CTE：MAX(seq)+1 + INSERT + 更新 tasks.updated_at（1RTT）。
        """
        sql = """
            WITH next_seq AS (
                SELECT COALESCE(MAX(seq), 0) + 1 AS seq FROM task_items WHERE task_id = %(tid)s
            ),
            ins AS (
                INSERT INTO task_items (task_id, seq, content, created_at)
                SELECT %(tid)s, seq, %(content)s, now() FROM next_seq
                RETURNING seq
            ),
            upd AS (
                UPDATE tasks SET updated_at = now() WHERE id = %(tid)s
            )
            SELECT seq AS result FROM ins;
        """
        result = self._execute_sql(sql, vars={"tid": task_id, "content": content})
        return _int_value(result)

    def add_result(self, task_id: int, item_id: int, result: Any) -> bool:
        """向 item 追加一条中间结果（result 列表）。

        追加语义：保留该 item 已收集的全部结果历史。
        单次 CTE：UPDATE item result + 更新 tasks.updated_at（1RTT）。
        Returns:
            True 表示成功（受影响行 > 0）。
        """
        self._execute_sql(
            "WITH upd_item AS ("
            "  UPDATE task_items SET result = COALESCE(result, '[]'::jsonb) || %(r)s::jsonb "
            "  WHERE task_id = %(tid)s AND seq = %(iid)s RETURNING seq"
            "), "
            "upd_task AS ("
            "  UPDATE tasks SET updated_at = now() WHERE id = %(tid)s"
            ") "
            "SELECT seq AS result FROM upd_item;",
            vars={"r": json.dumps(result if isinstance(result, list) else [result], ensure_ascii=False),
                  "tid": task_id, "iid": item_id},
        )
        return True

    # ── 读取 ──────────────────────────────────────────────
    def get(self, session_id: str | None = None, include_items: bool = True) -> list[Task]:
        """返回本 user 的任务列表（可限定 session，含 items）。

        单次 LEFT JOIN 取 tasks + items（1RTT），按 task 分组聚合。
        """
        sid = session_id or self.session_id
        if include_items:
            sql = """
                SELECT t.id, t.user_id, t.session_id, t.skill_name,
                       t.description, t.created_at, t.updated_at,
                       i.seq, i.task_id, i.content, i.result, i.completed_at
                FROM tasks t
                LEFT JOIN task_items i ON i.task_id = t.id
                WHERE t.user_id = %(uid)s AND t.session_id = %(sid)s
                ORDER BY t.id, i.seq;
            """
            rows = _rows(self._execute_sql(sql, vars={"uid": self.user_id, "sid": sid}))
            tasks: list[Task] = []
            task_map: dict[int, Task] = {}
            for row in rows:
                tid = _extract_id(row.get("id", 0))
                if tid not in task_map:
                    t = _task_from_row(row)
                    t.items = []
                    task_map[tid] = t
                    tasks.append(t)
                if row.get("seq") is not None:
                    task_map[tid].items.append(_item_from_row(row))
            return tasks
        else:
            rows = _rows(self._execute_sql(
                "SELECT * FROM tasks "
                "WHERE user_id = %(uid)s AND session_id = %(sid)s "
                "ORDER BY id;",
                vars={"uid": self.user_id, "sid": sid},
            ))
            return [_task_from_row(r) for r in rows]

    def _items_for(self, task_id: int) -> list[TaskItem]:
        rows = self._execute_sql(
            "SELECT * FROM task_items WHERE task_id = %(tid)s ORDER BY seq;",
            vars={"tid": task_id},
        )
        return [_item_from_row(r) for r in _rows(rows)]

    # ── 完成状态 ──────────────────────────────────────────
    def set_item_done(self, task_id: int, item_id: int, done: bool) -> tuple[TaskItem, bool]:
        """设置 task 下某 item 的完成状态；task 完成态由 cnt 派生（不写 tasks.status）。

        单次 CTE：UPDATE item + count 未完成 + bump tasks.updated_at + RETURNING item（1RTT）。
        Returns:
            (item, task_done)：更新后的 item，与该 task 是否已全部完成（完成判定归 DB）。
        """
        set_clause = "completed_at = now()" if done else "completed_at = NULL"
        sql = f"""
            WITH upd_item AS (
                UPDATE task_items SET {set_clause}
                WHERE task_id = %(tid)s AND seq = %(iid)s
                RETURNING seq, task_id, content, result, completed_at
            ),
            cnt AS (
                SELECT count(*)::int AS n
                FROM task_items
                WHERE task_id = %(tid)s AND completed_at IS NULL
            ),
            upd_task AS (
                UPDATE tasks SET updated_at = now() WHERE id = %(tid)s
            )
            SELECT
                (SELECT seq FROM upd_item) AS seq,
                (SELECT task_id FROM upd_item) AS task_id,
                (SELECT content FROM upd_item) AS content,
                (SELECT result FROM upd_item) AS result,
                (SELECT completed_at FROM upd_item) AS completed_at,
                ((SELECT n FROM cnt) = 0) AS done;
        """
        result = self._execute_sql(sql, vars={"tid": task_id, "iid": item_id})
        rows = _rows(result)
        if rows:
            row = rows[0]
            item = TaskItem(
                id=_int_value(row.get("seq", 0)),
                task_id=_int_value(row.get("task_id", 0)),
                content=row.get("content", ""),
                result=list(row.get("result") or []),
                completed_at=row.get("completed_at"),
            )
            return item, bool(row.get("done"))
        # item not found — return placeholder
        return TaskItem(id=item_id, task_id=task_id, content=""), False

    def is_done(self, task_id: int) -> bool:
        """task 是否已全部完成：无未完成 item（完成判定归 DB）。"""
        return _int_value(self._execute_sql(
            "SELECT count(*)::int AS n FROM task_items "
            "WHERE task_id = %(tid)s AND completed_at IS NULL;",
            vars={"tid": task_id},
        )) == 0

    def _item(self, task_id: int, item_id: int) -> TaskItem:
        rows = self._execute_sql(
            "SELECT * FROM task_items WHERE task_id = %(tid)s AND seq = %(iid)s;",
            vars={"tid": task_id, "iid": item_id},
        )
        for r in _rows(rows):
            return _item_from_row(r)
        return TaskItem(id=item_id, task_id=task_id, content="")

    # ── Gate（惰性检查）：执行脚本前调用 ──────────────────
    def gate_check(self, skill_name: str, session_id: str | None = None) -> dict:
        """检查 `session + skill_name` 下是否有未完成任务且有未完成 item。

        blocked=True 时附清单（items[].done 为展示派生字段）。
        单 skill 同 session 不并行——同 skill 命中多个未完成任务属异常，一并拒绝。

        单次 JOIN 取 tasks + 未完成 items（1RTT）。
        """
        sid = session_id or self.session_id
        rows = self._execute_sql(
            "SELECT t.id, t.user_id, t.session_id, t.skill_name, "
            "t.description, t.created_at, t.updated_at, "
            "i.seq, i.task_id, i.content, i.result, i.completed_at "
            "FROM tasks t "
            "INNER JOIN task_items i ON i.task_id = t.id AND i.completed_at IS NULL "
            "WHERE t.session_id = %(sid)s AND t.skill_name = %(sk)s "
            "ORDER BY t.id, i.seq;",
            vars={"sid": sid, "sk": skill_name},
        )
        return self._gate_result(rows, skill_name)

    def gate_check_by_task(self, task_id: int, session_id: str | None = None) -> dict:
        """按 task_id 精确 gate：多 SKILL 编排场景下跨 skill 收紧同一任务。

        与 gate_check 复用同一判定核心 `_gate_result`——只换查询条件
        （WHERE id = $tid 而非 skill_name），清单 / blocked / 返回结构完全一致。
        """
        sid = session_id or self.session_id
        rows = self._execute_sql(
            "SELECT t.id, t.user_id, t.session_id, t.skill_name, "
            "t.description, t.created_at, t.updated_at, "
            "i.seq, i.task_id, i.content, i.result, i.completed_at "
            "FROM tasks t "
            "INNER JOIN task_items i ON i.task_id = t.id AND i.completed_at IS NULL "
            "WHERE t.id = %(tid)s AND t.session_id = %(sid)s "
            "ORDER BY t.id, i.seq;",
            vars={"tid": task_id, "sid": sid},
        )
        return self._gate_result(rows, None)

    def _gate_result(self, rows: Any, skill_name: str | None) -> dict:
        """gate 判定核心（skill_name / task_id 两条查询共用）。

        从 JOIN 行按 task 分组收集未完成 item、计算 blocked、构造返回结构；
        skill_name 仅作展示字段，_gate_result(None) 时回落到任务实际归属。
        """
        pending_tasks: list[Task] = []
        task_map: dict[int, Task] = {}
        blocked = False
        for row in _rows(rows):
            tid = _extract_id(row.get("id", 0))
            if tid not in task_map:
                t = _task_from_row(row)
                t.items = []
                task_map[tid] = t
                pending_tasks.append(t)
            if row.get("seq") is not None:
                t = task_map[tid]
                t.items.append(_item_from_row(row))
                blocked = True

        if skill_name is None and pending_tasks:
            skill_name = pending_tasks[0].skill_name
        return {
            "blocked": blocked,
            "skill_name": skill_name or "",
            "tasks": [_task_to_dict(t) for t in pending_tasks],
        }


# ── 辅助 ─────────────────────────────────────────────────
def _int_value(v: Any, group_key: str | None = None) -> int:
    """把 SurrealDB count()/VALUE/GROUP 返回（int | [int] | [dict] | None）规范化为 int。

    group_key 用于 GROUP ALL 聚合（如 SELECT math::max(seq) AS m … → [{"m": N}]），
    空结果 dict 值为 None 时按 0 处理（item 从 1 起）。
    """
    if v is None:
        return 0
    if isinstance(v, list):
        return _int_value(v[0], group_key) if v else 0
    if isinstance(v, dict):
        if group_key:
            return _int_value(v.get(group_key, 0), None)
        v = v.get("result", 0)
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _extract_id(record: Any) -> int:
    """从 SurrealDB 创建返回的记录提取纯数字 id。

    SurrealDB SEQUENCE 生成纯数字 id；record 可能是 dict(id=N) 或字符串 'tasks:3'。
    """
    if isinstance(record, dict):
        v = record.get("id")
        if isinstance(v, int):
            return v
        # record string 'tasks:3'
        if isinstance(v, str) and ":" in v:
            try:
                return int(v.rsplit(":", 1)[-1])
            except ValueError:
                pass
    if isinstance(record, str) and ":" in record:
        try:
            return int(record.rsplit(":", 1)[-1])
        except ValueError:
            pass
    try:
        return int(record)
    except (TypeError, ValueError):
        return 0


def _rows(result: Any) -> list:
    """规范化 _execute_sql 返回为 list。"""
    if result is None:
        return []
    if isinstance(result, list):
        return result
    return [result]


def _task_from_row(row: dict) -> Task:
    return Task(
        id=_row_id(row),
        user_id=row.get("user_id", ""),
        session_id=row.get("session_id", ""),
        skill_name=row.get("skill_name", ""),
        description=row.get("description"),
    )


def _row_id(row: dict) -> int:
    """从记录行提取纯数字 id（task 的 record 主键：dict、record string 'tasks:N'、嵌套 record dict、纯 int）。"""
    return _extract_id(row.get("id", 0))


def _item_from_row(row: dict) -> TaskItem:
    return TaskItem(
        id=_int_value(row.get("seq", 0)),
        task_id=_int_value(row.get("task_id", 0)),
        content=row.get("content", ""),
        result=list(row.get("result") or []),
        completed_at=row.get("completed_at"),
    )


def _task_to_dict(t: Task) -> dict:
    return {
        "task_id": t.id,
        "skill": t.skill_name,
        "done": t.done,
        "items": [
            {"item_id": it.id, "content": it.content, "done": it.done}
            for it in t.items
        ],
    }
