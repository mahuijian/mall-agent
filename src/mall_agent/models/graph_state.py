from typing import TypedDict, Annotated, Any, Literal

from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages
from pydantic import BaseModel, Field


class EvidenceItem(TypedDict):
    source: str  # "rag_manual" | "order_snapshot" | "payment_gateway_logs"
    content: str  # 供 LLM 阅读的格式化摘要
    raw: dict[str, Any]  # 供纯 Python 护栏做确定性金额比对的原始字典！


# 集合追加
def evidence_reducer(existing: list[EvidenceItem] | None,
                     update: list[EvidenceItem] | Literal["__reset__"]) -> list[EvidenceItem]:
    if update == "__reset__":
        return []
    return (list(existing) if existing else []) + update


# 字典覆盖
def dict_merge_reducer(existing: dict[str, Any] | None,
                      update: dict[str, Any] | Literal["__reset__"]) -> dict[str, Any]:
    if update == "__reset__":
        return {}
    merged = dict(existing) if existing else {}
    merged.update(update)
    return merged

class RouteDecision(BaseModel):
    intent: Literal["fast_qa", "diagnosis_or_action"] = Field(
        description="简单通用规则咨询选 fast_qa；涉及具体订单号、报错码排查、退款/取消/状态修复选 diagnosis_or_action"
    )
    order_no: str | None = Field(default=None, description="提取的订单号，如 ORD202612250001")
    error_code: str | None = Field(default=None, description="提取的错误码，如 ERR_PAY_4002")
    rag_query: str = Field(description="用于检索售后政策或排障手册的核心查询词")


class MallGraphState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    user_id: str

    # 路由层提取字段
    intent: Literal["fast_qa", "diagnosis_or_action"]
    extracted_order_no: str | None
    extracted_error_code: str | None
    rag_query: str

    # 并行 Fan-out / Fan-in 聚合字段
    evidences: Annotated[list[EvidenceItem], evidence_reducer]
    order_snapshots: Annotated[dict[str, dict[str, Any]], dict_merge_reducer]

    # 确定性护栏与 HITL 审批控制字段
    step_count: int
    reject_count: int
    guardrail_decision: Literal["end", "retry_agent", "handoff", "human_review", "execute_tools"]
    handoff_reason: str
    # 本轮的审批结果
    approvals: dict[str, dict[str, Any]]


# 并行 Worker 的专属轻量输入 Schema（由 Send(node, payload) 传入）
class RagWorkerInput(TypedDict):
    query: str
    error_code: str | None


class DataWorkerInput(TypedDict):
    order_no: str
