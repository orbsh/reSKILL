"""
Agent Context Module

提供可扩展的 Agent 运行上下文管理。
支持用户 ID、会话 ID 以及任意元数据（如 Cookies、设备信息等）的存储与读取。
"""
from typing import Any

from pydantic import BaseModel, Field


class AgentContext(BaseModel):
    """
    Agent 运行上下文。

    用于统一管理 user_id, session_id 以及通过 metadata 传递的其他信息（如 Cookies）。
    使用 metadata 字段避免了每次新增信息都需要修改类定义的问题。
    """

    user_id: str | None = None
    session_id: str | None = None

    # 扩展字段：存储 cookies 或其他键值对元数据
    metadata: dict[str, Any] = Field(default_factory=dict)

    def set_cookie(self, key: str, value: str) -> None:
        """
        设置 cookie 值。

        Args:
            key: Cookie 名称 (例如 'token', 'session')
            value: Cookie 值
        """
        if "cookies" not in self.metadata:
            self.metadata["cookies"] = {}
        self.metadata["cookies"][key] = value

    def get_cookie(self, key: str) -> str | None:
        """
        获取 cookie 值。

        Args:
            key: Cookie 名称

        Returns:
            Cookie 值，如果不存在则返回 None
        """
        cookies = self.metadata.get("cookies", {})
        return cookies.get(key)

    def set_metadata(self, key: str, value: Any) -> None:
        """
        设置任意元数据。

        Args:
            key: 元数据键名
            value: 元数据值
        """
        self.metadata[key] = value

    def get_metadata(self, key: str) -> Any:
        """
        获取元数据。

        Args:
            key: 元数据键名

        Returns:
            元数据值
        """
        return self.metadata.get(key)

    def to_dict(self) -> dict[str, Any]:
        """
        将上下文转换为字典。

        Returns:
            包含所有上下文信息的字典
        """
        return self.model_dump()
