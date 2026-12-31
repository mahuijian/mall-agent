"""MCP 服务管理业务逻辑：配置 CRUD、敏感字段脱敏、连通性探测与工具发现。"""
import asyncio
import json
import logging
import time
import uuid
from typing import Any

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mall_agent.core.exceptions import AppError, ErrorCode
from mall_agent.infrastructure.db.base import utc_now
from mall_agent.infrastructure.db.models import McpServer
from mall_agent.infrastructure.db.session import SessionFactory
from mall_agent.repositories.mcp_repository import McpRepository
from mall_agent.schemas.mcp import (
    McpServerCreateRequest,
    McpServerData,
    McpServerListData,
    McpServerTestData,
    McpServerUpdateRequest,
    McpToolInfo,
    validate_transport_fields,
)

logger = logging.getLogger(__name__)


def _to_server_data(server: McpServer) -> McpServerData:
    return McpServerData(
        id=server.id,
        name=server.name,
        display_name=server.display_name,
        transport=server.transport,
        url=server.url,
        command=server.command,
        args=server.args,
        header_keys=sorted((server.headers or {}).keys()),
        env_keys=sorted((server.env or {}).keys()),
        timeout_seconds=server.timeout_seconds,
        enabled=server.enabled,
        description=server.description,
        last_health_status=server.last_health_status,
        last_checked_at=server.last_checked_at,
        last_error=server.last_error,
        created_at=server.created_at,
        updated_at=server.updated_at,
    )


def _build_connection_config(server: McpServer) -> dict[str, Any]:
    if server.transport in ("streamable_http", "sse"):
        conn: dict[str, Any] = {
            "transport": server.transport,
            "url": server.url,
        }
        if server.headers:
            conn["headers"] = server.headers
        return conn

    conn = {
        "transport": "stdio",
        "command": server.command,
        "args": server.args or [],
    }
    if server.env:
        conn["env"] = server.env
    return conn


def _extract_input_schema(tool: Any) -> dict[str, Any]:
    args_schema = getattr(tool, "args_schema", None)
    if isinstance(args_schema, dict):
        return args_schema
    if args_schema is not None and hasattr(args_schema, "model_json_schema"):
        return args_schema.model_json_schema()
    return {}


async def load_enabled_mcp_tools(
    session_factory: async_sessionmaker[AsyncSession] = SessionFactory,
) -> list[BaseTool]:
    """从 t_mcp_server 加载所有已启用的 MCP 工具，单个服务异常时跳过以免阻塞应用启动。"""
    async with session_factory() as db:
        servers, _ = await McpRepository(db).list_servers(enabled=True, limit=100)

    tools: list[BaseTool] = []
    for server in servers:
        conn_cfg = _build_connection_config(server)
        client = MultiServerMCPClient(connections={server.name: conn_cfg})
        try:
            server_tools = await asyncio.wait_for(
                client.get_tools(server_name=server.name),
                timeout=server.timeout_seconds,
            )
            for t in server_tools:
                t.metadata = {**(t.metadata or {}), "mcp_server": server.name}
            tools.extend(server_tools)
            logger.info("已加载 MCP 服务工具 name=%s count=%d", server.name, len(server_tools))
        except Exception as exc:  # noqa: BLE001
            logger.warning("启动加载 MCP 工具失败，已跳过 name=%s error=%s", server.name, exc)
    return tools


class McpService:
    def __init__(self, db: AsyncSession, repo: McpRepository) -> None:
        self._db = db
        self._repo = repo

    async def _require_server(self, server_id: uuid.UUID) -> McpServer:
        server = await self._repo.get_by_id(server_id)
        if server is None:
            raise AppError(ErrorCode.MCP_SERVER_NOT_FOUND, "MCP 服务不存在", http_status=404)
        return server

    async def create_server(self, req: McpServerCreateRequest) -> McpServerData:
        async with self._db.begin():
            existing = await self._repo.get_by_name(req.name)
            if existing is not None:
                raise AppError(
                    ErrorCode.MCP_SERVER_EXISTS,
                    f"MCP 服务名称 {req.name!r} 已存在",
                    http_status=409,
                )
            server = McpServer(
                name=req.name,
                display_name=req.display_name,
                transport=req.transport,
                url=req.url,
                command=req.command,
                args=req.args,
                headers=req.headers,
                env=req.env,
                timeout_seconds=req.timeout_seconds,
                enabled=req.enabled,
                description=req.description,
            )
            await self._repo.create(server)
        return _to_server_data(server)

    async def list_servers(
        self,
        *,
        enabled: bool | None = None,
        keyword: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> McpServerListData:
        rows, total = await self._repo.list_servers(
            enabled=enabled, keyword=keyword, offset=offset, limit=limit
        )
        return McpServerListData(
            items=[_to_server_data(r) for r in rows],
            total=total,
            offset=offset,
            limit=limit,
        )

    async def get_server(self, server_id: uuid.UUID) -> McpServerData:
        server = await self._require_server(server_id)
        return _to_server_data(server)

    async def update_server(self, server_id: uuid.UUID, req: McpServerUpdateRequest) -> McpServerData:
        async with self._db.begin():
            server = await self._require_server(server_id)
            updates = req.model_dump(exclude_unset=True)
            for field, value in updates.items():
                setattr(server, field, value)

            try:
                validate_transport_fields(server.transport, server.url, server.command)  # type: ignore[arg-type]
            except ValueError as exc:
                raise AppError(ErrorCode.PARAM_INVALID, str(exc), http_status=400) from exc

            await self._db.flush()
        return _to_server_data(server)

    async def set_enabled(self, server_id: uuid.UUID, enabled: bool) -> McpServerData:
        async with self._db.begin():
            server = await self._require_server(server_id)
            server.enabled = enabled
            await self._db.flush()
        return _to_server_data(server)

    async def delete_server(self, server_id: uuid.UUID) -> None:
        async with self._db.begin():
            server = await self._require_server(server_id)
            await self._repo.delete(server)

    async def test_connection(self, server_id: uuid.UUID) -> McpServerTestData:
        """探测 MCP 服务连通性并拉取工具列表，同时将健康状态写回数据库。"""
        server = await self._require_server(server_id)
        server_name = server.name
        timeout_seconds = server.timeout_seconds
        conn_cfg = _build_connection_config(server)
        # 结束查询触发的隐式事务，避免外部网络探测期间长期占用数据库事务且导致后续 begin() 冲突
        await self._db.rollback()

        client = MultiServerMCPClient(connections={server_name: conn_cfg})

        t0 = time.perf_counter()
        healthy = False
        error_msg: str | None = None
        tools_info: list[McpToolInfo] = []

        try:
            tools = await asyncio.wait_for(
                client.get_tools(server_name=server_name),
                timeout=timeout_seconds,
            )
            healthy = True
            tools_info = [
                McpToolInfo(
                    name=t.name,
                    description=getattr(t, "description", "") or "",
                    input_schema=_extract_input_schema(t),
                )
                for t in tools
            ]
        except Exception as exc:  # noqa: BLE001
            error_msg = str(exc) or exc.__class__.__name__
            logger.warning("MCP health check failed name=%s error=%s", server_name, error_msg)

        latency_ms = int((time.perf_counter() - t0) * 1000)

        async with self._db.begin():
            server = await self._require_server(server_id)
            server.last_health_status = "HEALTHY" if healthy else "UNHEALTHY"
            server.last_checked_at = utc_now()
            server.last_error = error_msg
            await self._db.flush()

        return McpServerTestData(
            server_id=server.id,
            name=server.name,
            healthy=healthy,
            latency_ms=latency_ms,
            tools_count=len(tools_info),
            tools=tools_info,
            error=error_msg,
        )
