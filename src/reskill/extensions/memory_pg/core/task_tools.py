"""任务记忆工具 - 注入到 Agent 的 tools 列表

提供 memento_create / memento_read / memento_update 三个工具，
让 Agent 显式管理多步任务（task list，两层表 tasks + task_items）。

- memento_create：建任务（带 skill_name + 可选 description）+ 建首条 item
- memento_update：更新 item 的完成状态和/或追加中间结果（一个函数承载两个动作）
  —— 写结果 和 标记完成 是同一次收集动作的两个面，拆分反而增加 LLM 负担
- memento_read：整任务列表整理为带短 id 的 markdown TODO

docstring 首行为 description、Args 段逐参数说明，由 engine 的
`_function_schema_from_docstring` 解析为 openai function schema。
"""
import json
import logging
from typing import Any

logger = logging.getLogger("skillforge.memory.task_tools")


def create_task_tools(task_mgr=None) -> list:
    """创建任务记忆工具列表（闭包绑定 TaskListManager）。

    task_mgr 为 None 时惰性降级为"记忆未启用"占位（兼容 CLI 无 manager 场景）。

    Returns:
        工具函数列表，可直接传给 Agent(tools=[...] / memory_tools=[...]）。
    """
    if task_mgr is None:
        def _unavailable() -> str:
            return json.dumps({"error": "任务记忆未启用"}, ensure_ascii=False)
        return [_unavailable]

    def memento_create(task_id: int | None = None, skill_name: str | None = None,
                       content: str = "", description: str | None = None) -> str:
        """创建任务项：无 task_id 时新建任务（skill_name 必带，可选 description），有则追加 item。返回短 task_id / item_id。

        Args:
            task_id: 可选，已有任务的任务 id；不传则新建任务
            skill_name: 新建任务时必带，任务基于的 skill 名（无 task_id 时作 gate 兜底关联）
            content: 任务项描述（收集什么）
            description: 可选，任务描述（kanban 卡片主标题，仅新建任务时有效）
        """
        try:
            if task_id is None:
                if not skill_name:
                    return json.dumps({"success": False, "error": "skill_name 必须提供（新建任务）"}, ensure_ascii=False)
                tid = task_mgr.create(skill_name, description=description)
                created = True
            else:
                tid = int(task_id)
                created = False
            item_id = task_mgr.add_item(tid, content)
            msg = f"已记录任务项 #{item_id}（任务 #{tid}）"
            if created:
                msg = f"已新建任务 #{tid} 并记录首条任务项 #{item_id}"
            return json.dumps({"success": True, "task_id": tid, "item_id": item_id,
                               "message": msg}, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to create task item: {e}")
            return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

    def memento_update(task_id: int, item_id: int, done: bool | None = None,
                       result: Any = None) -> str:
        """更新任务项：可选标记完成状态，可选追加一条中间结果。参数均可选，至少传一个。

        Args:
            task_id: 任务 id
            item_id: 任务项 id
            done: True 标记完成，False 标记未完成；不传则不改变完成状态
            result: 要追加的中间结果（dict/str/数字），会追加到该 item 的结果列表；
                    不传则不追加
        """
        try:
            mgr = task_mgr
            if result is not None:
                mgr.add_result(int(task_id), int(item_id), result)

            if done is None:
                # 只写结果：读取当前 item 与 task 派生完成态返回
                item = mgr._item(int(task_id), int(item_id))
                task_done = mgr.is_done(int(task_id))
                return json.dumps({"success": True, "item_id": int(item_id),
                                   "task_id": int(task_id), "item_done": item.done,
                                   "task_status": "done" if task_done else "running",
                                   "appended_result": True,
                                   "message": f"已追加结果到任务项 #{item_id}"}, ensure_ascii=False)

            item, task_done = mgr.set_item_done(int(task_id), int(item_id), bool(done))
            status = "done" if task_done else "running"
            return json.dumps({"success": True, "item_id": int(item_id), "task_id": int(task_id),
                               "item_done": item.done, "task_status": status,
                               "message": f"任务项 #{item_id} {'完成' if done else '重开'}；任务状态：{status}"},
                              ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to update task: {e}")
            return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

    def memento_read(session_id: str | None = None) -> str:
        """整理本会话全部任务为带短 id 的 markdown TODO 清单（task + items + 完成状态 + 结果）。

        Args:
            session_id: 可选，默认当前会话
        """
        try:
            tasks = task_mgr.get(session_id=session_id or task_mgr.session_id)
            if not tasks:
                return json.dumps({"success": True, "tasks": [], "markdown": "（暂无任务）"}, ensure_ascii=False)
            lines = ["当前任务清单："]
            for t in tasks:
                icon = "✅" if t.done else "🔄"
                title = t.description or t.skill_name
                state = "（完成）" if t.done else ""
                lines.append(f"- [{icon}] 任务 #{t.id} {title}{state}")
                for it in t.items:
                    mark = "x" if it.done else " "
                    line = f"  - [{mark}] #{it.id} {it.content}"
                    if it.result:
                        line += f" 结果: {json.dumps(it.result, ensure_ascii=False)}"
                    lines.append(line)
            return json.dumps({
                "success": True,
                "tasks": [_task_json(t) for t in tasks],
                "markdown": "\n".join(lines),
            }, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to read tasks: {e}")
            return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

    return [memento_create, memento_update, memento_read]


def _task_json(t) -> dict:
    return {
        "task_id": t.id,
        "skill": t.skill_name,
        "description": t.description,
        "done": t.done,
        "items": [
            {"item_id": it.id, "content": it.content, "done": it.done, "result": it.result}
            for it in t.items
        ],
    }
