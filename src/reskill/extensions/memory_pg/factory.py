"""记忆系统工厂 — 统一配置，产出两个组件

将 PostgreSQL 连接参数、LLM 配置、记忆配置集中管理：
- tools(): list — 长期记忆工具（memory_store/search/forget/checkpoint）
- session(): ConversationMemory — Prefix Checkpoint（按 session 缓存）
- task_list()/task_tools(): 任务记忆（两层表 + memento 工具）
"""
import logging
from typing import Any

from .core.conversation_memory import ConversationMemory
from .core.memory_manager import MemoryManager
from .core.memory_tools import create_memory_tools
from .core.task_list import TaskListManager
from .core.task_tools import create_task_tools

logger = logging.getLogger("skillforge.memory.factory")


class MemoryFactory:
    """记忆系统工厂（基于 PostgreSQL）"""

    def __init__(
        self,
        postgres_config: Any,  # PostgresConfig
        llm_config: Any,       # LLMConfig
        memory_config: Any,    # MemoryConfig
    ):
        self._pg = postgres_config
        self._llm = llm_config
        self._memory = memory_config
        self._session_cache: dict[str, ConversationMemory] = {}

    def manager(self, user_id: str) -> MemoryManager:
        """长期记忆管理器"""
        return MemoryManager(
            host=self._pg.host,
            port=self._pg.port,
            username=self._pg.username,
            password=self._pg.password,
            db=self._pg.database,
            user_id=user_id,
        )

    def tools(self, user_id: str, session_memory: ConversationMemory | None = None) -> list:
        """记忆工具列表（memory_store/search/forget，可选 checkpoint）"""
        mm = self.manager(user_id)
        return create_memory_tools(mm, session_memory=session_memory)

    def session(self, user_id: str) -> ConversationMemory | None:
        """会话记忆（Prefix Checkpoint），按 user 缓存"""
        if user_id in self._session_cache:
            return self._session_cache[user_id]

        if not self._memory.enabled:
            return None

        try:
            cm = ConversationMemory(
                host=self._pg.host,
                port=self._pg.port,
                username=self._pg.username,
                password=self._pg.password,
                db=self._pg.database,
                user_id=user_id,
                checkpoint_threshold=self._memory.checkpoint_threshold,
            )
            self._session_cache[user_id] = cm
            return cm
        except Exception as e:
            logger.warning(f"创建 ConversationMemory 失败：{e}")
            return None

    def task_list(self, user_id: str, session_id: str) -> TaskListManager | None:
        """任务记忆管理器（Task List），惰性构建，不缓存（每次执行独立连接）"""
        if not self._memory.enabled:
            return None
        try:
            return TaskListManager(
                host=self._pg.host,
                port=self._pg.port,
                username=self._pg.username,
                password=self._pg.password,
                db=self._pg.database,
                user_id=user_id,
                session_id=session_id,
            )
        except Exception as e:
            logger.warning(f"创建 TaskListManager 失败：{e}")
            return None

    def task_tools(self, user_id: str, session_id: str) -> list:
        """任务记忆工具（memento_create/read/update_status）"""
        mgr = self.task_list(user_id, session_id)
        return create_task_tools(task_mgr=mgr) if mgr else create_task_tools()
