"""LangGraph HITL 审批流请求 DTO。"""
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class StreamRunRequest(BaseModel):
    thread_id: str | None = Field(default=None, description="不传则新建会话")
    message: str = Field(min_length=1, max_length=2000)


class ApproveDecision(BaseModel):
    type: Literal["approve"]
    tool_call_id: str


class EditDecision(BaseModel):
    type: Literal["edit"]
    tool_call_id: str
    args: dict[str, Any]


class RejectDecision(BaseModel):
    type: Literal["reject"]
    tool_call_id: str
    feedback: str = Field(min_length=2, max_length=500)


Decision = Annotated[ApproveDecision | EditDecision | RejectDecision, Field(discriminator="type")]


class ResumeRunRequest(BaseModel):
    thread_id: str
    interrupt_id: str = Field(description="审批单号，防止对过期/已处理的审批重复提交")
    decisions: list[Decision] = Field(min_length=1)
