from typing import TypedDict, Annotated, Any, Literal

from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages

def report_reducer(existing: list[dict[str, Any]] | None,
                   update: list[dict[str, Any]] | Literal["__reset__"]) -> list[dict[str, Any]]:
    """本轮结论池：追加合并；每轮开始时用 "__reset__" 清空（沿用第四周 evidence_reducer 的套路）。"""
    if update == "__reset__":
        return []
    return [*(existing or []), *update]

class SupervisorState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]  # ★ 只有 Human + 最终 AI
    user_id: str
    order_no: str | None
    error_code: str | None

    pending_task: str  # 主管刚派出的任务
    reports: Annotated[list[dict[str, Any]], report_reducer]
    supervisor_steps: int
    handoff_reason: str | None
