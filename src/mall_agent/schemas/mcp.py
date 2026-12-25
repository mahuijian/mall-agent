"""MCP 服务管理请求与响应 DTO。"""
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

McpTransport = Literal["streamable_http", "sse", "stdio"]
McpHealthStatus = Literal["UNKNOWN", "HEALTHY", "UNHEALTHY"]


def validate_transport_fields(
    transport: McpTransport,
    url: str | None,
    command: str | None,
) -> None:
    """校验不同传输协议下的必填连接参数，避免无效配置入库。"""
    if transport in ("streamable_http", "sse"):
        if not url or not url.startswith(("http://", "https://")):
            raise ValueError("streamable_http / sse 协议必须提供以 http:// 或 https:// 开头的 url")
    elif transport == "stdio":
        if not command:
            raise ValueError("stdio 协议必须提供 command")


class McpServerCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$",
                      examples=["mall-mcp-server"])
    display_name: str | None = Field(default=None, max_length=128, examples=["商城订单 MCP 服务"])
    transport: McpTransport = "streamable_http"
    url: str | None = Field(default=None, max_length=512, examples=["http://127.0.0.1:8090/mcp"])
    command: str | None = Field(default=None, max_length=256)
    args: list[str] | None = None
    headers: dict[str, str] | None = None
    env: dict[str, str] | None = None
    timeout_seconds: int = Field(default=15, ge=1, le=300)
    enabled: bool = True
    description: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def _check_transport(self) -> "McpServerCreateRequest":
        validate_transport_fields(self.transport, self.url, self.command)
        return self


class McpServerUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    display_name: str | None = Field(default=None, max_length=128)
    transport: McpTransport | None = None
    url: str | None = Field(default=None, max_length=512)
    command: str | None = Field(default=None, max_length=256)
    args: list[str] | None = None
    headers: dict[str, str] | None = None
    env: dict[str, str] | None = None
    timeout_seconds: int | None = Field(default=None, ge=1, le=300)
    enabled: bool | None = None
    description: str | None = Field(default=None, max_length=512)


class McpServerStatusRequest(BaseModel):
    enabled: bool


class McpServerData(BaseModel):
    """MCP 服务详情响应（敏感 headers / env 仅返回键名，不回传明文凭证）。"""
    id: uuid.UUID
    name: str
    display_name: str | None
    transport: str
    url: str | None
    command: str | None
    args: list[str] | None
    header_keys: list[str]
    env_keys: list[str]
    timeout_seconds: int
    enabled: bool
    description: str | None
    last_health_status: str
    last_checked_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class McpServerListData(BaseModel):
    items: list[McpServerData]
    total: int
    offset: int
    limit: int


class McpToolInfo(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any] = Field(default_factory=dict)


class McpServerTestData(BaseModel):
    server_id: uuid.UUID
    name: str
    healthy: bool
    latency_ms: int
    tools_count: int
    tools: list[McpToolInfo]
    error: str | None = None
