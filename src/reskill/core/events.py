"""
事件定义模块

定义引擎响应中使用的流式事件类。
此模块不依赖任何外部引擎（如 agno），供所有引擎和消费者共同使用。
"""
from typing import Any


class ReasoningContentDeltaEvent:
    """思考内容增量事件"""
    def __init__(self, reasoning_content: str = ""):
        self.reasoning_content = reasoning_content
        self.content = reasoning_content  # 兼容字段


class RunContentEvent:
    """运行内容事件"""
    def __init__(self, content: str = "", reasoning_content: str = ""):
        self.content = content
        self.reasoning_content = reasoning_content


class ToolCallStartedEvent:
    """工具调用开始事件"""
    def __init__(self, tool=None):
        self.tool = tool


class ToolCallCompletedEvent:
    """工具调用完成事件"""
    def __init__(self, tool=None):
        self.tool = tool


class RunCompletedEvent:
    """运行完成事件"""
    def __init__(self, content: str = "", reasoning_messages: list | None = None, metrics: Any | None = None):
        self.content = content
        self.reasoning_messages = reasoning_messages
        self.metrics = metrics
