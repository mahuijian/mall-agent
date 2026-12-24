from dataclasses import Field
from typing import Literal, Any, Annotated

from pydantic import BaseModel


class ApproveDecision(BaseModel):
    type: Literal["approve"]
    tool_call_id: str

class EditDecision(BaseModel):
    type: Literal["edit"]
    tool_call_id: str
    args: dict[str, Any]                      # 修改后的完整参数

class RejectDecision(BaseModel):
    type: Literal["reject"]
    tool_call_id: str
    feedback: str = Field(min_length=2, max_length=500)   # 驳回必须写理由

Decision = Annotated[ApproveDecision | EditDecision | RejectDecision, Field(discriminator="type")]