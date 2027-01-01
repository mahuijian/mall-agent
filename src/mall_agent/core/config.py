from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseModel):
    """应用基础信息。对应 spring.application.* 与 spring.profiles.active。"""
    name: str = "mall-agent"
    display_name: str = "商城客服订单智能体"
    version: str = "0.1.0"
    env: Literal["local", "test", "dev", "prod"] = "local"
    log_level: str = "INFO"


class DatabaseSettings(BaseModel):
    """PostgreSQL 连接与连接池配置。对应 spring.datasource.*（含 Hikari 参数）。"""
    host: str = "localhost"
    port: int = Field(5432, ge=1, le=65535)
    name: str = "mall_agent"
    user: str = "mall_agent"  # 应用账号，不使用超级用户
    password: SecretStr  # 无默认值，必须提供 DB__PASSWORD
    ssl_mode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = "prefer"
    pool_size: int = Field(10, ge=1)  # 常驻连接数
    max_overflow: int = Field(20, ge=0)  # 峰值时额外允许的连接数
    pool_timeout_seconds: int = Field(30, ge=1)  # 等待连接的最长时间，超时直接报错
    pool_recycle_seconds: int = Field(1800, ge=60)  # 连接用满后回收，避免被防火墙静默断开
    statement_timeout_ms: int = Field(5000, ge=100)  # 单条 SQL 超时，防止慢查询占满连接池
    echo_sql: bool = False  # 打印 SQL，仅排查问题时开启

    @property
    def url(self) -> str:
        # 密码可能包含 @ : / 等字符，必须 URL 编码，否则连接串解析错误
        pwd = quote_plus(self.password.get_secret_value())
        return f"postgresql+asyncpg://{self.user}:{pwd}@{self.host}:{self.port}/{self.name}"


class LLMSettings(BaseModel):
    """大模型配置（OpenAI 兼容协议，可切换 DeepSeek、通义千问或私有化部署）。"""
    api_key: SecretStr  # 必须提供 LLM__API_KEY
    base_url: str | None = None  # 空字符串在代码中按未配置处理
    chat_model: str = "deepseek-flash"  # 主模型：回答与工具调用
    summary_model: str = "gpt-4o-mini"  # 轻量模型：摘要压缩
    tokenizer_model: str = "gpt-4o"  # 只用于选择 tiktoken 编码，不发请求
    timeout_seconds: float = Field(60, gt=0)
    max_retries: int = Field(2, ge=0, le=5)  # SDK 内置重试：网络错误、429、5xx
    chat_temperature: float = Field(0.2, ge=0, le=2)
    summary_temperature: float = Field(0.0, ge=0, le=2)  # 摘要要求稳定
    # 缓存路由键：与前缀哈希一起决定请求落到哪台机器。留空则不发送。
    prompt_cache_key: str | None = "mall-agent-chat-v1"


class ContextSettings(BaseModel):
    """上下文预算与裁剪策略，对应 Day 5 的核心配置。"""
    max_tokens: int = Field(6000, gt=0)  # 历史类内容的硬上限
    summary_trigger_tokens: int = Field(4000, gt=0)  # 历史超过此值，触发滚动摘要
    keep_recent_turns: int = Field(4, ge=1)  # 摘要时保留最近 N 轮原文
    max_window_turns: int = Field(20, ge=1)  # 滑动窗口最多保留的轮数
    trim_low_watermark: float = Field(0.7, gt=0, lt=1)  # 超预算时一次裁到的水位
    tool_output_max_chars: int = Field(2000, gt=0)  # 工具结果截断长度


class AgentSettings(BaseModel):
    """Agent 循环相关配置。"""
    max_tool_rounds: int = Field(5, ge=1, le=10)  # 单条消息最多工具回合，防止死循环
    # 静态前缀低于此值时缓存无法生效，启动时告警
    cache_prefix_min_tokens: int = Field(1024, ge=0)
    # 单轮对话最大推理循环步数（防死循环刷爆Token）
    max_steps: int = Field(6, ge=0)
    # 人工或护栏累计最大驳回次数
    max_reject_count: int = Field(3, ge=0)
    # AI 可提请审批的单笔退款金额硬上限（超过直接转高级专员）
    max_ai_refund_amount: int | float = Field(2000.0, ge=0)


class SecuritySettings(BaseModel):
    """安全相关配置。JWT 密钥通过 .env 中的 SECURITY__JWT_SECRET 覆盖。"""
    cors_origins: list[str] = []  # 前端域名白名单
    jwt_secret: SecretStr = Field(default=SecretStr("dev-mall-agent-secret-change-me"))
    jwt_expire_minutes: int = Field(default=120, ge=1)


class RagSettings(BaseModel):
    """RAG 与 Qdrant 配置。"""
    tenant: str = Field("8888", min_length=1)
    qdrant_url: str = Field(min_length=1)


_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """配置总入口。字段结构与 application.yml 的层级一一对应。"""
    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",  # DB__HOST -> db.host
        case_sensitive=False,
        extra="ignore",  # 忽略与本项目无关的环境变量（如 POSTGRES_PASSWORD）
    )

    app: AppSettings = Field(default_factory=AppSettings)
    db: DatabaseSettings
    llm: LLMSettings
    context: ContextSettings = Field(default_factory=ContextSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    rag: RagSettings

    @model_validator(mode="after")
    def _check_consistency(self) -> "Settings":
        """跨字段校验：在启动时拦截配置错误，而不是等到线上才暴露。"""
        c = self.context
        if c.summary_trigger_tokens >= c.max_tokens:
            raise ValueError("context.summary_trigger_tokens 必须小于 context.max_tokens")
        if c.keep_recent_turns > c.max_window_turns:
            raise ValueError("context.keep_recent_turns 不能大于 context.max_window_turns")
        if self.app.env in "prod" and self.db.echo_sql:
            raise ValueError("prod 禁止开启 db.echo_sql，避免泄露数据")
        return self


@lru_cache
def get_settings() -> Settings:
    """进程内单例。测试中修改环境变量后，需要调用 get_settings.cache_clear()。"""
    return Settings()
