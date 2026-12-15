"""Agent 记忆工具 - 注入到 Agent 的 tools 列表

提供 memory_store / memory_search / memory_forget / memory_checkpoint 四个工具，
让 Agent 可以显式地管理用户的长期记忆。

Agno 2.x 工具格式：普通 Python 函数 + docstring，由 Agent 自动转换为 JSON Schema。
"""
import json
import logging

from .memory_manager import MemoryManager

logger = logging.getLogger("skillforge.memory.tools")


def create_memory_tools(memory_manager: MemoryManager, session_memory=None) -> list:
    """创建记忆工具列表

    Args:
        memory_manager: 已配置好 user_id 的 MemoryManager 实例
        session_memory: ConversationMemory 实例（用于 memory_checkpoint 工具）
    Returns:
        工具函数列表，可直接传给 Agent(tools=[...])
    """

    def memory_store(content: str, category: str = "fact", importance: int = 3, tags: str = "") -> str:
        """存储一条长期记忆。当用户提到重要偏好、事实、决策或上下文信息时调用。

        Args:
            content: 记忆内容（一句话概括）
            category: 类别: preference（偏好）、fact（事实）、decision（决策）、context（上下文）
            importance: 重要程度 1-5（1=闲聊细节，5=关键决策），默认 3
            tags: 关键词标签，逗号分隔，如 "部署,生产环境"
        """
        tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
        try:
            memory_id = memory_manager.store(
                content=content,
                category=category,
                importance=importance,
                tags=tag_list,
            )
            return json.dumps({
                "success": True,
                "memory_id": memory_id,
                "message": f"记忆已存储：{content[:50]}...",
            }, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to store memory: {e}")
            return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

    def memory_search(query: str, top_k: int = 5) -> str:
        """搜索相关的长期记忆。使用向量语义搜索 + 关键词全文搜索，融合排序返回最相关的记忆。
        同时搜索 checkpoint 摘要（历史对话压缩知识），使用相同的混合检索策略。

        Args:
            query: 搜索关键词或语义描述
            top_k: 返回条数，默认 5
        """
        try:
            memories = memory_manager.search(query=query, top_k=top_k)
            results = [
                {
                    "id": m.id,
                    "content": m.content,
                    "category": m.category,
                    "importance": m.importance,
                    "tags": m.tags,
                    "source": "memory",
                    "search_mode": m.search_mode,
                }
                for m in memories
            ]

            # 搜索 checkpoint 摘要（跨 session）
            if session_memory is not None:
                checkpoints = session_memory.search_checkpoints(query=query, limit=top_k)
                for cp in checkpoints:
                    results.append({
                        "id": f"checkpoint:{cp.get('session_id')}:{cp.get('checkpoint_index')}",
                        "content": cp.get("summary", ""),
                        "category": "checkpoint",
                        "importance": 0,
                        "tags": [],
                        "session_id": cp.get("session_id"),
                        "created_at": cp.get("created_at"),
                        "source": "checkpoint",
                        "search_mode": cp.get("search_mode"),
                    })

            return json.dumps({
                "success": True,
                "count": len(results),
                "memories": results,
            }, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to search memories: {e}")
            return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

    def memory_forget(memory_id: str) -> str:
        """删除一条记忆。当用户要求忘记某些信息时调用。

        Args:
            memory_id: 记忆 ID
        """
        try:
            memory_manager.forget(memory_id=memory_id)
            return json.dumps({
                "success": True,
                "message": f"记忆 {memory_id} 已删除",
            }, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to forget memory: {e}")
            return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

    tools = [memory_store, memory_search, memory_forget]

    # Prefix Checkpoint: 添加 checkpoint 工具（需要 session_memory）
    if session_memory is not None:
        def memory_checkpoint(user_id: str, summary: str) -> str:
            """将对话压缩为 checkpoint。当对话累积到一定长度时调用。

            Args:
                user_id: 用户 ID（用于检索该用户的对话历史）
                summary: 对话摘要（由 LLM 生成，描述这段对话的核心内容）
            """
            try:
                # 获取最后一条消息的时间作为截止点
                messages = session_memory.get_messages_range(user_id)
                if not messages:
                    return json.dumps({"success": False, "error": "无消息可压缩"}, ensure_ascii=False)
                # 执行压缩
                result = session_memory.compress_and_checkpoint(
                    user_id, messages[-1].created_at, summary
                )
                if result:
                    return json.dumps({
                        "success": True,
                        "checkpoint_index": result.checkpoint_index,
                        "message": f"Checkpoint #{result.checkpoint_index} 已创建",
                    }, ensure_ascii=False)
                return json.dumps({"success": False, "error": "压缩失败"}, ensure_ascii=False)
            except Exception as e:
                logger.error(f"Failed to create checkpoint: {e}")
                return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)

        tools.append(memory_checkpoint)

    return tools
