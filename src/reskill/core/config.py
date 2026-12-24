from typing import Annotated, Any, Literal

from pydantic import BaseModel, Discriminator, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources import PydanticBaseSettingsSource

from .settings import FileSettingsSource

# ── Token 提取器 ──────────────────────────────────────────────

class TokenExtractor(BaseModel):
    """Token 提取器基类"""

class HeaderExtractor(TokenExtractor):
    type: Literal["header"] = "header"
    name: str = "access-token"

class CookieExtractor(TokenExtractor):
    type: Literal["cookie"] = "cookie"
    name: str = "HrmApiCookie"

class QueryExtractor(TokenExtractor):
    type: Literal["query"] = "query"
    param: str = "token"

class BodyExtractor(TokenExtractor):
    type: Literal["body"] = "body"
    field: str = "token"  # JSON body 中的字段名

TokenExtractorType = Annotated[
    HeaderExtractor | CookieExtractor | QueryExtractor | BodyExtractor,
    Discriminator("type"),
]


# ── 认证配置 ─────────────────────────────────────────────────

class TokenConfig(BaseModel):
    """Token 验证接口配置"""
    api_url: str = ""
    method: str = "POST"
    timeout: float = 10.0
    path: str = ""  # 从响应提取 user_id 的路径
    extractors: list[TokenExtractorType] = []  # 从客户端请求提取 token
    verify_as: TokenExtractorType = HeaderExtractor(name="access-token")  # 发送给验证接口的方式

class VarConfig(BaseModel):
    """变量注入配置（path 或 extractors 二选一）"""
    path: str | None = None  # 从验证响应提取
    extractors: list[TokenExtractorType] | None = None  # 从客户端请求直接提取

class StaticAuthConfig(BaseModel):
    """直接注入：模拟请求头 + 模拟验证响应，让 auth.vars 双源原样复用。"""

    headers: dict[str, str] = Field(
        default_factory=lambda: {"x-user-token": "local-user-token"}
    )
    cookies: dict[str, str] = Field(default_factory=dict)
    query: dict[str, str] = Field(default_factory=dict)
    response: dict[str, Any] = Field(
        default_factory=lambda: {
            "data": {
                "id": "local-user",
                "display_name": "Local User",
            }
        }
    )

class AuthConfig(BaseModel):
    """认证配置"""
    # `dev` 不是"跳过验证"，是"这条连接就是 static 的那个用户"：不需要表单，也没有登录门。
    mode: Literal["token", "static", "dev"] = "static"
    token: TokenConfig = Field(default_factory=lambda: TokenConfig(path="data.id"))
    vars: dict[str, VarConfig] = Field(default_factory=dict)
    static: StaticAuthConfig = Field(default_factory=StaticAuthConfig)


class AgentConfig(BaseModel):
    """Agent 配置"""
    name: str = "Assistant"
    description: str | None = None
    instructions: str | None = None
    debug_mode: bool = False
    max_tool_steps: int = 20  # 工具轮上限，防止死循环


class EngineConfig(BaseModel):
    """引擎配置"""
    model_config = SettingsConfigDict(extra="ignore")

    data_dir: str = ".hermes_data"  # 数据存储目录（相对于 cwd）
    user_subdir: bool = True  # 是否按 user_id 创建子目录实现用户隔离
    enable_system_skill: bool = False  # 是否启用系统自带技能


class CliConfig(BaseModel):
    """CLI 配置"""
    user_id: str | None = None
    session_id: str | None = None
    cookies: dict[str, str] | None = None
    headers: dict[str, str] | None = None


class SkillsConfig(BaseModel):
    model_config = SettingsConfigDict(env_prefix="SF_SKILLS_", extra="ignore")
    """技能配置"""
    base_url: str | None = None
    path: list[str] = ["."]


class PostgresConfig(BaseModel):
    """PostgreSQL 配置（记忆层存储后端，替代 SurrealDB）"""
    model_config = SettingsConfigDict(extra="ignore")

    host: str = "localhost"
    port: int = 5432
    username: str = "root"
    password: str = "root"
    database: str = "memories"

    @property
    def conninfo(self) -> str:
        """拼接 psycopg conninfo（供 CLI 等直接使用）。"""
        import psycopg.conninfo

        return psycopg.conninfo.make_conninfo(
            host=self.host,
            port=self.port,
            user=self.username,
            password=self.password,
            dbname=self.database,
            client_encoding="utf8",
        )


class RefluxConfig(BaseModel):
    """reflux 部署配置（快照缓存模式与审计）"""

    model_config = SettingsConfigDict(extra="ignore")

    # dynamic = 纯 WebSocket；hybrid = 可缓存路由先走 HTTP 结构帧再 WebSocket 接上。
    # static 需要无认证且所有路由 pure，reSKILL 有登录链，故不在可选范围内。
    mode: Literal["dynamic", "hybrid"] = "dynamic"
    cache_dir: str | None = None
    cache_codec: Literal["acc", "json"] = "acc"
    audit_interval: float = 300.0
    audit_disable_after: int = 3
    # 部署的覆盖样式表（reflux ADR 0017）：由 reflux 在 `/_reflux/app.css` 伺服并链进页面，
    # 排在 reSKILL 自带的 reskill.css 之后。只放对 fluxen trait.css 的覆盖；路径相对进程工作目录；
    # 缺省 = 页面只有渲染器与 reskill.css。
    stylesheet: str | None = None


class ServerConfig(BaseModel):
    """服务器配置"""

    host: str = "0.0.0.0"
    port: int = 8000
    push_url: str | None = None  # 推送接口地址，用于注入到脚本进程
    response_model: str | None = None  # 服务响应中使用的模型名，用于标识服务身份
    tool_call_format: str = "<call>{tool_name}</call>"  # 工具调用输出格式（用于不支持工具调用的聊天程序）
    tool_call_result_format: str = "<result>{{tool_result}}</result>"  # 工具调用结果输出格式
    tool_call_error_format: str = "❌[工具失败] {{tool_name}}"  # 工具调用失败输出格式
    enable_cot: bool = True  # 是否输出上游 CoT（思考过程）
    enable_tool_call: bool = True  # 是否输出上游工具调用（fn call）
    ws_ping_interval: int = 5  # WebSocket ping 间隔（秒）
    ws_ping_timeout: int = 5  # WebSocket ping 超时时间（秒）
    debug_dump_dir: str = ""  # 若设置，每次 LLM 请求前把完整上下文(messages+tools)以 YAML 落盘


class LLMConfig(BaseModel):
    """LLM 配置"""
    model: str = "openai:gpt-4o-mini"
    api_key: str | None = None
    base_url: str | None = None
    reasoning: bool | None = None  # 启用/禁用模型思考 (None=自动检测, False=禁用, True=强制启用)
    reasoning_effort: Literal["", "minimal", "low", "medium", "high"] | None = None  # 模型思考配额（None=使用服务端默认）


class MemoryConfig(BaseModel):
    """记忆系统配置"""
    model_config = SettingsConfigDict(extra="ignore")

    enabled: bool = False  # 是否启用记忆系统

    # 工作记忆：滚动快照配置
    checkpoint_threshold: int = 100       # 每 N 条消息压缩一次

    # 默认记忆数据库名（PostgresConfig.database，此处为兼容保留）
    database: str = "memories"


class ExtensionsConfig(BaseModel):
    """扩展机制配置（ADR-0011）。"""

    model_config = SettingsConfigDict(extra="ignore")

    paths: list[str] = Field(default_factory=lambda: ["extensions"])
    """Project extension roots, searched in order before the packaged built-ins."""
    path: str = "extensions"
    """Legacy single root; use `paths` instead."""
    enabled: list[str] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)
    # Extensions that must load: a failure here stops startup even when `strict` is off (ADR 0008).
    required: list[str] = Field(default_factory=list)
    event_timeout: float = 30.0
    strict: bool = False
    # 主配置覆盖扩展自身配置：[extensions.config.<ext_name>] key = value
    config: dict[str, dict[str, Any]] = Field(default_factory=dict)


class LoggingConfig(BaseModel):
    """日志配置"""

    level: str = "INFO"
    # 输出目标二选一：
    #   log_dir 为空/None → 仅控制台（logfmt）
    #   log_dir 指定目录  → 仅文件（JSONL，按天旋转，输出到该目录）
    log_dir: str | None = None
    # 保留的历史日志文件份数，旧的自动删除
    backup_count: int = 30


def _resolve_config_path() -> str:
    """解析配置文件名字，支持通过 SKILLFORGE_CONFIG 环境变量覆盖（可含或不含扩展名）。"""
    import os
    return os.environ.get("SKILLFORGE_CONFIG") or "config"


class Settings(BaseSettings):
    """全局配置"""
    model_config = SettingsConfigDict(
        env_prefix="SKILLFORGE__",
        env_nested_delimiter="__",
        extra="ignore",
    )

    engine: EngineConfig = Field(default_factory=EngineConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    postgres: PostgresConfig = Field(default_factory=PostgresConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    cli: CliConfig = Field(default_factory=CliConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    extensions: ExtensionsConfig = Field(default_factory=ExtensionsConfig)
    reflux: RefluxConfig = Field(default_factory=RefluxConfig)
    extension: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """Per-extension settings: ``[extension.<name>]`` in the main config."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # 优先级：环境变量 > CLI/init 参数 > 配置文件（多格式自动探测）
        return (
            env_settings,
            init_settings,
            FileSettingsSource(settings_cls, config_name=_resolve_config_path()),
        )


def reload_settings(config_path: str | None = None) -> Settings:
    """重新加载配置，可选指定配置文件路径。

    Args:
        config_path: 配置文件路径，如果为 None 则使用默认或环境变量指定的路径

    Returns:
        重新加载后的 Settings 实例
    """
    global settings
    import os
    if config_path:
        os.environ["SKILLFORGE_CONFIG"] = config_path
    settings = Settings()
    return settings


settings = Settings()
