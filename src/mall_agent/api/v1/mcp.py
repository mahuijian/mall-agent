"""MCP 服务管理接口。"""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from mall_agent.api.deps import get_mcp_service
from mall_agent.core.responses import ApiResponse
from mall_agent.schemas.mcp import (
    McpServerCreateRequest,
    McpServerData,
    McpServerListData,
    McpServerStatusRequest,
    McpServerTestData,
    McpServerUpdateRequest,
)
from mall_agent.services.mcp_service import McpService

router = APIRouter(prefix="/mcp/servers", tags=["MCP 管理"])


@router.post(
    "",
    status_code=201,
    response_model=ApiResponse[McpServerData],
    summary="注册 MCP 服务",
)
async def create_mcp_server(
    body: McpServerCreateRequest,
    svc: Annotated[McpService, Depends(get_mcp_service)],
) -> ApiResponse[McpServerData]:
    return ApiResponse(data=await svc.create_server(body))


@router.get(
    "",
    response_model=ApiResponse[McpServerListData],
    summary="分页查询 MCP 服务列表",
)
async def list_mcp_servers(
    svc: Annotated[McpService, Depends(get_mcp_service)],
    enabled: Annotated[bool | None, Query(description="按启用状态筛选")] = None,
    keyword: Annotated[str | None, Query(max_length=64, description="按名称或描述模糊搜索")] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ApiResponse[McpServerListData]:
    return ApiResponse(
        data=await svc.list_servers(enabled=enabled, keyword=keyword, offset=offset, limit=limit)
    )


@router.get(
    "/{server_id}",
    response_model=ApiResponse[McpServerData],
    summary="查看 MCP 服务详情",
)
async def get_mcp_server(
    server_id: uuid.UUID,
    svc: Annotated[McpService, Depends(get_mcp_service)],
) -> ApiResponse[McpServerData]:
    return ApiResponse(data=await svc.get_server(server_id))


@router.patch(
    "/{server_id}",
    response_model=ApiResponse[McpServerData],
    summary="更新 MCP 服务配置",
)
async def update_mcp_server(
    server_id: uuid.UUID,
    body: McpServerUpdateRequest,
    svc: Annotated[McpService, Depends(get_mcp_service)],
) -> ApiResponse[McpServerData]:
    return ApiResponse(data=await svc.update_server(server_id, body))


@router.patch(
    "/{server_id}/status",
    response_model=ApiResponse[McpServerData],
    summary="启用或停用 MCP 服务",
)
async def set_mcp_server_status(
    server_id: uuid.UUID,
    body: McpServerStatusRequest,
    svc: Annotated[McpService, Depends(get_mcp_service)],
) -> ApiResponse[McpServerData]:
    return ApiResponse(data=await svc.set_enabled(server_id, body.enabled))


@router.delete(
    "/{server_id}",
    response_model=ApiResponse[None],
    summary="删除 MCP 服务",
)
async def delete_mcp_server(
    server_id: uuid.UUID,
    svc: Annotated[McpService, Depends(get_mcp_service)],
) -> ApiResponse[None]:
    await svc.delete_server(server_id)
    return ApiResponse(data=None)


@router.post(
    "/{server_id}/test",
    response_model=ApiResponse[McpServerTestData],
    summary="探测 MCP 服务连通性并发现可用工具",
)
async def test_mcp_server(
    server_id: uuid.UUID,
    svc: Annotated[McpService, Depends(get_mcp_service)],
) -> ApiResponse[McpServerTestData]:
    return ApiResponse(data=await svc.test_connection(server_id))
