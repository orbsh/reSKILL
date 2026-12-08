"""基于 structlog 的日志初始化：控制台 logfmt 或文件 JSONL（按天旋转，输出到目录）。

作为 reSKILL 的辅助工具提供：

    from reskill.utils.logging import setup_logging
"""
from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog


def add_event_prefix(logger, method_name, event_dict):
    """自动从 logger name 提取模块前缀，注入到 event 字段。

    logger name 格式: reskill.<module.path>
    注入后 event: <module>.<原始event>

    例: logger name = "reskill.utils.http", event = "request-start"
        → event = "agno.db-save-context"
    """
    name = getattr(logger, "name", "")
    if name.startswith("reskill."):
        prefix = name[len("reskill."):]
        # 只取第一级模块名（engine, server, infra 等）
        prefix = prefix.split(".")[0]
        event = event_dict.get("event", "")
        if event and not event.startswith(prefix + "."):
            event_dict["event"] = f"{prefix}.{event}"
    return event_dict


# 共用的 structlog 预处理器：在数据进入底层 handler 之前，统一提取时间戳、级别等核心元数据
shared_processors = [
    structlog.contextvars.merge_contextvars,     # 自动合并 thread/async-local 的上下文变量
    add_event_prefix,                            # 自动从 logger name 注入模块前缀到 event
    structlog.processors.add_log_level,          # 添加字段: level
    structlog.processors.TimeStamper(fmt="iso"), # 添加字段: timestamp (ISO 8601 格式)
    structlog.processors.StackInfoRenderer(),    # 渲染调用栈信息
    structlog.processors.format_exc_info,        # 自动格式化异常 traceback
]


def _resolve_dir(log_dir: str) -> Path:
    """解析日志目录：绝对路径直接使用，相对路径相对于当前工作目录解析。"""
    p = Path(log_dir)
    if not p.is_absolute():
        p = Path.cwd() / p
    return p.resolve()


def _build_handlers(log_dir: Path | None) -> list[logging.Handler]:
    """构建 Handler。

    - log_dir 为 None → 仅控制台（logfmt）。
    - log_dir 指定   → 仅文件（JSONL，文件名使用进程启动时间）。
    """
    if log_dir is None:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                processor=structlog.processors.LogfmtRenderer(),  # 终端输出 logfmt
                foreign_pre_chain=shared_processors,
            )
        )
        return [console_handler]

    log_dir.mkdir(parents=True, exist_ok=True)
    # 文件名使用进程启动时间：2026-08-07T14-30-00.jsonl
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%S")
    log_path = log_dir / f"{ts}.jsonl"
    file_handler = logging.FileHandler(str(log_path), encoding="utf-8")
    file_handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processor=structlog.processors.JSONRenderer(),  # 文件输出 JSONL（自动带换行符）
            foreign_pre_chain=shared_processors,
        )
    )
    return [file_handler]


def setup_logging(
    level: str = "INFO",
    log_dir: str | None = None,
) -> None:
    """初始化日志。

    输出目标二选一：
    - ``log_dir`` 为空或未指定 → 仅控制台（logfmt）。
    - ``log_dir`` 指定目录     → 仅文件（JSONL，文件名使用进程启动时间）。

    Args:
        level: 日志级别（如 "INFO"、"DEBUG"）。
        log_dir: 日志输出目录。绝对路径直接传入，相对路径相对于当前工作目录解析。
    """
    # 重置根 logger，避免重复添加 handler
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    log_dir_path = _resolve_dir(log_dir) if log_dir else None
    for handler in _build_handlers(log_dir_path):
        root.addHandler(handler)
    root.setLevel(level.upper())

    # 正式配置 structlog 顶层行为
    structlog.configure(
        processors=shared_processors
        + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,  # 桥梁：将数据包传递给上文的 Formatter
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),  # 使用标准库工厂
        cache_logger_on_first_use=True,
    )

    # 让 uvicorn/uvloop 等第三方日志也走同一管道
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True

    # 抑制第三方库的冗余日志
    for name in ("httpx", "httpcore", "agno"):
        logging.getLogger(name).setLevel(logging.WARNING)


def init_logging(
    level: str | None = None,
    log_dir: str | None = None,
    **context: Any,
) -> None:
    """从框架全局配置初始化日志，免传参。

    供框架入口（API / CLI）和技能（独立新进程）直接调用，无需手动传配置：

        from reskill.utils.logging import init_logging
        init_logging(skill_name="orders-fetch")

    未显式传参时，读取 ``settings.logging.level`` 与 ``settings.logging.log_dir``；
    显式传入的参数优先。技能进程内可复用框架配置，保证与主进程日志行为一致。

    ``context`` 中的键值会绑定到当前线程/async 上下文（contextvars），
    之后该上下文内所有日志自动携带这些字段，无需逐条传入。
    """
    from reskill.core.config import settings

    setup_logging(
        level=level or settings.logging.level,
        log_dir=log_dir if log_dir is not None else settings.logging.log_dir,
    )
    if context:
        structlog.contextvars.bind_contextvars(**context)
