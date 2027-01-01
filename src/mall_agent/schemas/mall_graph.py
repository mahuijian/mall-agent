"""商城排障智能体（mall_graph）请求 DTO。"""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    thread_id: str = Field(..., min_length=1, max_length=128)
    # user_id 仅保留向后兼容，实际身份一律以鉴权依赖 CurrentUser 为准，不信任请求体
    user_id: str | None = Field(default=None, min_length=1, max_length=64)
    message: str = Field(..., min_length=1, max_length=4000)


class ApprovalDecisionItem(BaseModel):
    tool_call_id: str = Field(..., min_length=1, max_length=128)
    type: Literal["approve", "edit", "reject"]
    args: dict[str, Any] | None = None
    feedback: str | None = Field(default=None, max_length=1000)


class ResumeApprovalRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    thread_id: str = Field(..., min_length=1, max_length=128)
    # reviewer_id 仅保留向后兼容，实际审批人身份一律以鉴权依赖 CurrentUser 为准
    reviewer_id: str | None = Field(default=None, min_length=1, max_length=64)
    decisions: list[ApprovalDecisionItem] = Field(..., min_length=1)
