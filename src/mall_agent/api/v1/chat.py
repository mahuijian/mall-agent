"""智能客服会话接口。"""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from mall_agent.api.deps import get_chat_service, get_current_user_id
from mall_agent.core.responses import ApiResponse
from mall_agent.schemas.chat import (CreateSessionData, CreateSessionRequest, MemoryStats,
                                     SendMessageData, SendMessageRequest, SessionDetailData)
from mall_agent.services.chat_service import ChatService

router = APIRouter(prefix="/chat", tags=["智能客服"])

@router.post("/sessions", status_code=201, response_model=ApiResponse[CreateSessionData],
             summary="创建会话")
async def create_session(
    body: CreateSessionRequest,
    user_id: Annotated[int, Depends(get_current_user_id)],
    svc: Annotated[ChatService, Depends(get_chat_service)],
) -> ApiResponse[CreateSessionData]:
    session_id = await svc.create_session(user_id, body.title)
    return ApiResponse(data=CreateSessionData(session_id=session_id))


@router.post("/sessions/{session_id}/messages", response_model=ApiResponse[SendMessageData],
             summary="发送一条用户消息")
async def send_message(
    session_id: uuid.UUID,
    body: SendMessageRequest,
    user_id: Annotated[int, Depends(get_current_user_id)],
    svc: Annotated[ChatService, Depends(get_chat_service)],
) -> ApiResponse[SendMessageData]:
    result = await svc.chat(session_id, user_id, body.message)
    return ApiResponse(data=SendMessageData(
        session_id=result.session_id,
        reply=result.reply,
        memory=MemoryStats(
            summarized=result.summarized,
            dropped_turns=result.dropped_turns,
            context_tokens_est=result.context_tokens_est,
            cached_tokens=result.cached_tokens,
        ),
    ))


@router.get("/sessions/{session_id}", response_model=ApiResponse[SessionDetailData],
            summary="查看会话摘要与活跃消息")
async def get_session(
    session_id: uuid.UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    svc: Annotated[ChatService, Depends(get_chat_service)],
) -> ApiResponse[SessionDetailData]:
    return ApiResponse(data=await svc.get_session_detail(session_id, user_id))