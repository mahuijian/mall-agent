"""FastAPI：/runs/stream + /runs/resume 状态闭环。"""
import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, Field, ValidationError

from mall_agent.agent.langgraph_tool import TOOLS_BY_NAME

logger = logging.getLogger(__name__)


# ======================= 请求体 =======================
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


# ======================= 审批单存储（教学版：内存 CAS） =======================
class ApprovalStore:
    """生产环境换成 t_hitl_approval 表：UPDATE ... WHERE interrupt_id=? AND status='PENDING'"""

    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def create_pending(self, thread_id: str, interrupt_id: str, user_id: str, payload: dict) -> None:
        async with self._lock:
            self._rows.setdefault(interrupt_id, {
                "thread_id": thread_id, "interrupt_id": interrupt_id, "user_id": user_id,
                "payload": payload, "status": "PENDING", "created_at": datetime.now(UTC).isoformat(),
            })

    async def try_claim(self, interrupt_id: str, reviewer_id: str, decisions: list[dict]) -> bool:
        """CAS：PENDING -> PROCESSING，只有一个审批人能抢到"""
        async with self._lock:
            row = self._rows.get(interrupt_id)
            if row is None or row["status"] != "PENDING":
                return False
            row.update(status="PROCESSING", reviewer_id=reviewer_id, decisions=decisions,
                       decided_at=datetime.now(UTC).isoformat())
            return True

    async def finish(self, interrupt_id: str, ok: bool) -> None:
        async with self._lock:
            if row := self._rows.get(interrupt_id):
                row["status"] = "DONE" if ok else "PENDING"  # 失败退回 PENDING，允许重试

    async def list_pending(self) -> list[dict]:
        return [r for r in self._rows.values() if r["status"] == "PENDING"]


# ======================= 身份（教学版：从 Header 取） =======================
async def current_user_id(x_user_id: Annotated[str, Header()]) -> str:
    return x_user_id


async def current_reviewer_id(x_reviewer_id: Annotated[str, Header()]) -> str:
    # 生产：校验 JWT + 角色（如 ROLE_REFUND_APPROVER），P0 操作还可以要求双人复核
    return x_reviewer_id


# ======================= SSE 工具 =======================
def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


async def run_graph_events(
        graph, graph_input: Any, config: dict, store: ApprovalStore, on_finish=None
) -> AsyncIterator[str]:
    """把 LangGraph 的多路流翻译成前端 SSE 事件。/runs/stream 与 /runs/resume 共用。"""
    thread_id = config["configurable"]["thread_id"]
    user_id = config["configurable"]["user_id"]
    ok = False
    yield sse("run_started", {"thread_id": thread_id})
    try:
        async for mode, chunk in graph.astream(
                graph_input, config, stream_mode=["messages", "updates", "custom"]
        ):
            if mode == "messages":
                msg, meta = chunk
                if meta.get("langgraph_node") == "agent" and isinstance(msg, AIMessageChunk) and msg.content:
                    yield sse("token", {"text": msg.content})
            elif mode == "custom":
                yield sse("progress", chunk)
            elif mode == "updates":
                if "__interrupt__" in chunk:  # ← 挂起信号
                    for intr in chunk["__interrupt__"]:
                        await store.create_pending(thread_id, intr.id, user_id, intr.value)
                        yield sse("interrupt", {"thread_id": thread_id, "interrupt_id": intr.id,
                                                "payload": intr.value})
                    continue
                for node, update in chunk.items():
                    if node == "tools" and update:
                        for m in update.get("messages", []):
                            if isinstance(m, ToolMessage):
                                yield sse("tool_result", {"tool": m.name, "tool_call_id": m.tool_call_id,
                                                          "status": m.status, "content": m.content})
        snapshot = await graph.aget_state(config)
        status = "interrupted" if snapshot.interrupts else "completed"
        ok = True
        yield sse("done", {"thread_id": thread_id, "status": status})
    except Exception as e:  # noqa: BLE001
        logger.exception("graph run failed thread_id=%s", thread_id)
        yield sse("error", {"thread_id": thread_id, "message": str(e)})
    finally:
        if on_finish:
            await on_finish(ok)


# ======================= 路由 =======================
router = APIRouter(prefix="/graph/runs", tags=["runs"])

def _store(request: Request) -> ApprovalStore:
    return request.app.state.approval_store


@router.post("/stream", summary="发起或继续对话，运行到结束或挂起")
async def stream_run(
        req: StreamRunRequest, request: Request, user_id: Annotated[str, Depends(current_user_id)]
) -> StreamingResponse:
    graph = request.app.state.graph["day_3_approvals_graph"]
    thread_id = req.thread_id or f"th_{uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id, "user_id": user_id}, "recursion_limit": 25}

    if req.thread_id:
        snap = await graph.aget_state(config)
        if snap.values and snap.values.get("user_id") != user_id:
            raise HTTPException(403, "无权访问该会话")
        if snap.interrupts:
            # 挂起期间若允许追加新消息，会出现"tool_call 没有对应 ToolMessage"的协议错误
            raise HTTPException(409, "该会话有待审批的高危操作，审批完成前不能继续对话")

    graph_input = {"messages": [HumanMessage(req.message)], "user_id": user_id}
    return StreamingResponse(
        run_graph_events(graph, graph_input, config, _store(request)),
        media_type="text/event-stream", headers=SSE_HEADERS,
    )


def validate_decisions(payload: dict, decisions: list[Decision]) -> None:
    actions = {a["tool_call_id"]: a for a in payload["actions"]}
    ids = [d.tool_call_id for d in decisions]
    if len(ids) != len(set(ids)) or set(ids) != set(actions):
        raise HTTPException(422, f"必须对每个待审批操作给出且仅给出一个决策：{sorted(actions)}")
    for d in decisions:
        action = actions[d.tool_call_id]
        if d.type not in action["allowed_decisions"]:
            raise HTTPException(422, f"{action['tool_name']} 不允许 {d.type}")
        if isinstance(d, EditDecision):
            tool = TOOLS_BY_NAME[action["tool_name"]]
            try:  # 用工具自身的参数 Schema 校验人工修改后的参数（类比 Java 的 @Valid）
                d.args = tool.tool_call_schema.model_validate(d.args).model_dump()
            except ValidationError as e:
                raise HTTPException(422, f"修改后的参数不合法：{e.errors(include_url=False)}") from e


@router.post("/resume", summary="提交 Approve / Edit / Reject，恢复执行")
async def resume_run(
        req: ResumeRunRequest, request: Request, reviewer_id: Annotated[str, Depends(current_reviewer_id)]
) -> StreamingResponse:
    graph, store = request.app.state.graph["day_3_approvals_graph"], _store(request)
    snap = await graph.aget_state({"configurable": {"thread_id": req.thread_id}})
    if not snap.interrupts:
        raise HTTPException(409, "该会话没有待审批操作（可能已被他人处理）")
    pending = snap.interrupts[0]
    if pending.id != req.interrupt_id:
        raise HTTPException(409, "审批单已过期，请刷新后重试")
    validate_decisions(pending.value, req.decisions)

    decisions = [d.model_dump() for d in req.decisions]
    if not await store.try_claim(req.interrupt_id, reviewer_id, decisions):
        raise HTTPException(409, "该审批单正在处理或已处理")

    # ⚠ user_id 必须取会话原主人（顾客），不能用审批人的身份去执行工具
    config = {"configurable": {"thread_id": req.thread_id, "user_id": snap.values["user_id"]},
              "recursion_limit": 25}
    resume_value = {"decisions": decisions, "reviewer_id": reviewer_id,
                    "reviewed_at": datetime.now(UTC).isoformat()}

    async def on_finish(ok: bool) -> None:
        await store.finish(req.interrupt_id, ok)

    return StreamingResponse(
        run_graph_events(graph, Command(resume=resume_value), config, store, on_finish),
        media_type="text/event-stream", headers=SSE_HEADERS,
    )


@router.get("/{thread_id}", summary="查询会话状态与待审批详情")
async def get_run(thread_id: str, request: Request) -> dict:
    snap = await request.app.state.graph["day_3_approvals_graph"].aget_state({"configurable": {"thread_id": thread_id}})
    if not snap.values:
        raise HTTPException(404, "会话不存在")
    return {
        "thread_id": thread_id,
        "status": "interrupted" if snap.interrupts else ("running" if snap.next else "idle"),
        "pending": [{"interrupt_id": i.id, "payload": i.value} for i in snap.interrupts],
        "last_message": snap.values["messages"][-1].content if snap.values.get("messages") else None,
    }


@router.get("/approvals/pending", summary="待办列表")
async def list_pending(request: Request) -> list[dict]:
    return await _store(request).list_pending()
