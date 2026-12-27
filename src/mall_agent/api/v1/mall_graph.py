import logging
from typing import Any, Literal

from fastapi import APIRouter
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    thread_id: str
    user_id: str
    message: str


class ApprovalDecisionItem(BaseModel):
    tool_call_id: str
    type: Literal["approve", "edit", "reject"]
    args: dict[str, Any] | None = None
    feedback: str | None = None


class ResumeApprovalRequest(BaseModel):
    thread_id: str
    reviewer_id: str
    decisions: list[ApprovalDecisionItem]


# ======================= 路由 =======================
router = APIRouter(prefix="/agent/graph", tags=["agent"])


@router.post("/chat")
async def chat_endpoint(req: ChatRequest) -> dict[str, Any]:
    config = {"configurable": {"thread_id": req.thread_id, "user_id": req.user_id}}
    graph = app.state.graph["mall_graph"]

    await graph.ainvoke({"messages": [HumanMessage(req.message)]}, config=config)
    snapshot = await graph.aget_state(config)

    # 检查是否停在了 HITL interrupt() 人工审批挂起点
    if snapshot.tasks and snapshot.tasks[0].interrupts:
        return {
            "status": "WAITING_APPROVAL",
            "thread_id": req.thread_id,
            "interrupt_payload": snapshot.tasks[0].interrupts[0].value,
        }

    return {
        "status": "COMPLETED",
        "thread_id": req.thread_id,
        "reply": snapshot.values["messages"][-1].content,
    }


@router.post("/approve")
async def approve_endpoint(req: ResumeApprovalRequest) -> dict[str, Any]:
    config = {"configurable": {"thread_id": req.thread_id}}
    graph = app.state.graph["mall_graph"]

    resume_cmd = Command(
        resume={
            "reviewer_id": req.reviewer_id,
            "decisions": [d.model_dump(exclude_none=True) for d in req.decisions],
        }
    )
    await graph.ainvoke(resume_cmd, config=config)
    snapshot = await graph.aget_state(config)

    if snapshot.tasks and snapshot.tasks[0].interrupts:
        return {
            "status": "WAITING_APPROVAL",
            "thread_id": req.thread_id,
            "interrupt_payload": snapshot.tasks[0].interrupts[0].value,
        }

    return {
        "status": "COMPLETED",
        "thread_id": req.thread_id,
        "reply": snapshot.values["messages"][-1].content,
    }
