"""请求与响应 DTO"""
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CreateSessionRequest(BaseModel):
    title: str | None = Field(None, max_length=128, examples=["订单咨询"])


class CreateSessionData(BaseModel):
    session_id: uuid.UUID


class DeleteSessionData(BaseModel):
    session_id: uuid.UUID


class SendMessageRequest(BaseModel):
    # str_strip_whitespace：自动去掉首尾空白，纯空格输入会被判为长度不足
    model_config = ConfigDict(str_strip_whitespace=True)
    message: str = Field(..., min_length=1, max_length=2000,
                         examples=["帮我查一下订单 00000000 到哪了？"])


class MemoryStats(BaseModel):
    """裁剪与缓存统计，便于前端和测试观察记忆机制是否生效。"""
    summarized: bool
    dropped_turns: int
    context_tokens_est: int
    cached_tokens: int


class SendMessageData(BaseModel):
    session_id: uuid.UUID
    reply: str
    memory: MemoryStats


class SessionDetailData(BaseModel):
    session_id: uuid.UUID
    summary: str | None
    summary_version: int
    active_messages: int
    active_tokens_est: int
    recent_messages: list[dict[str, Any]]


class SessionListItem(BaseModel):
    session_id: uuid.UUID
    title: str | None
    channel: str
    status: str
    summary_version: int
    created_at: datetime
    updated_at: datetime


class SessionListData(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[SessionListItem]