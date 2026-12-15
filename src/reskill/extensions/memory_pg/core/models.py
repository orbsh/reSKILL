"""记忆系统数据模型

定义 Memory、Category 等核心数据结构。
"""
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class MemoryCategory(StrEnum):
    """记忆类别"""
    PREFERENCE = "preference"  # 用户偏好
    FACT = "fact"              # 事实信息
    DECISION = "decision"      # 决策记录
    CONTEXT = "context"        # 上下文信息


class Memory(BaseModel):
    """单条记忆"""
    # 迁移后 id 是 PostgreSQL bigserial（int）；保留 str 以兼容旧 SurrealDB record id 反序列化
    id: int | str | None = None
    user_id: str
    content: str
    category: MemoryCategory
    importance: int = Field(default=3, ge=1, le=5)  # 1=闲聊细节, 5=关键决策
    tags: list[str] = Field(default_factory=list)
    embedding: list[float] | None = None  # 向量嵌入（PostgreSQL 里由 plpython3u 触发器生成）
    source_session: str | None = None
    source_turn_start: int | None = None
    source_turn_end: int | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    search_mode: str | None = None  # 本次检索模式："hybrid" 混合向量+全文 / "fulltext" 纯全文
