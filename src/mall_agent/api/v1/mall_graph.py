"""商城排障智能体（mall_graph）HTTP 路由。"""
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from mall_agent.api.deps import get_current_user, get_mall_graph_service
from mall_agent.schemas.user import CurrentUser
from mall_agent.schemas.mall_graph import ChatRequest, ResumeApprovalRequest
from mall_agent.services.mall_graph_service import MallGraphService

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

router = APIRouter(prefix="/agent/graph", tags=["agent"])


@router.post("/chat", summary="发起商城智能体排障对话（SSE 流式）")
async def chat_endpoint(
    req: ChatRequest,
    request: Request,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    svc: Annotated[MallGraphService, Depends(get_mall_graph_service)],
) -> StreamingResponse:
    stream = await svc.start_chat(
        thread_id=req.thread_id,
        user_id=current_user.user_id,
        tenant_id=current_user.tenant_id,
        user_role=current_user.role,
        message=req.message,
        is_disconnected=request.is_disconnected,
    )
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/approve", summary="提交人工审批决策并恢复流式执行（SSE 流式）")
async def approve_endpoint(
    req: ResumeApprovalRequest,
    request: Request,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    svc: Annotated[MallGraphService, Depends(get_mall_graph_service)],
) -> StreamingResponse:
    stream = await svc.prepare_resume_stream(
        thread_id=req.thread_id,
        reviewer_id=current_user.user_id,
        decisions=req.decisions,
        is_disconnected=request.is_disconnected,
    )
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)
