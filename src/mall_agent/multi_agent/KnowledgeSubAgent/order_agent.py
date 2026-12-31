"""订单执行子 Agent：退款 / 取消 / 状态补偿。高危写操作，内置确定性护栏 + HITL 审批。"""
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.graph import add_messages
from langgraph.types import interrupt

from mall_agent.multi_agent.evidence_store import EvidenceStore
from mall_agent.multi_agent.prompts import ORDER_PROMPT
from mall_agent.multi_agent.react_subagent import build_react_subagent, merge_active_skills, reject_all
from mall_agent.skills.dynamic_tool_router import DynamicToolRouter
from mall_agent.skills.skill_registry import SkillRegistry

logger = logging.getLogger(__name__)
OrderReader = Callable[[str], Awaitable[dict[str, Any] | None]]


class OrderInput(TypedDict):
    task: str
    user_id: str
    order_no: NotRequired[str | None]


class OrderOutput(TypedDict):
    report: dict[str, Any]


class OrderState(TypedDict, total=False):
    task: str
    user_id: str
    order_no: str | None
    messages: Annotated[list[AnyMessage], add_messages]
    active_skills: Annotated[list[str], merge_active_skills]  # 记录当前已激活的技能名
    tool_rounds: int
    report: dict[str, Any]


def make_order_guard(order_reader: OrderReader, max_refund_amount: float):
    async def order_guard(ai: AIMessage, state: dict[str, Any], config: RunnableConfig) -> list[ToolMessage] | None:
        # ---------- 第 1 关：纯 Python 确定性护栏 ----------
        errors: dict[str, str] = {}
        for tc in ai.tool_calls:
            args = tc.get("args") or {}
            order_no = str(args.get("order_no", "")).strip().upper()
            # ★ 一律实时回查订单，绝不相信任何 LLM 摘要里的金额（摘要是"有损压缩"！）
            order = await order_reader(order_no) if order_no else None
            if order is None:
                errors[tc["id"]] = f"[护栏拦截] 未找到订单 {order_no or '(空)'}，请先核实订单号"
                continue
            if tc["name"] == "create_refund":
                amount = float(args.get("amount", 0))
                refundable = round(float(order["paid_amount"]) - float(order["refunded_amount"]), 2)
                if amount <= 0:
                    errors[tc["id"]] = "[护栏拦截] 退款金额必须大于 0 元"
                elif amount > max_refund_amount:
                    errors[tc["id"]] = f"[护栏拦截] 超过 AI 提审上限 {max_refund_amount:.2f} 元，请在结论中建议主管转人工"
                elif amount > refundable:
                    errors[tc["id"]] = f"[护栏拦截] 申请 {amount:.2f} 元超过可退余额 {refundable:.2f} 元"
        if errors:
            logger.warning("order_guard 确定性护栏拦截 tools=%s errors=%s",
                           [tc["name"] for tc in ai.tool_calls if tc["id"] in errors], errors)
            return reject_all(ai, errors)

        # ---------- 第 2 关：HITL 人工审批（和第四周的前端审批协议保持一致）----------
        # 注意：恢复执行时，本函数会从头重新执行，上面的 order_reader 会再跑一次 → 必须是只读、幂等的
        logger.info("order_guard 触发人工审批挂起 tools=%s", [tc["name"] for tc in ai.tool_calls])
        resume: dict[str, Any] = interrupt({
            "type": "order_approval",
            "agent": "order_agent",
            "actions": [{"tool_call_id": tc["id"], "tool": tc["name"], "args": tc["args"]} for tc in ai.tool_calls],
        })
        decisions = {d["tool_call_id"]: d for d in resume.get("decisions", [])}
        rejected = {
            tc["id"]: f"[人工驳回] {decisions.get(tc['id'], {}).get('comment') or '审批未通过'}"
            for tc in ai.tool_calls
            if not decisions.get(tc["id"], {}).get("approved")
        }
        logger.info("order_guard 收到审批结果 total=%d rejected=%d", len(ai.tool_calls), len(rejected))
        return reject_all(ai, rejected) if rejected else None

    return order_guard


def build_order_agent(
    llm: Any,
    evidence_store: EvidenceStore,
    *,
    tools: Sequence[BaseTool] = (),
    order_reader: OrderReader,
    max_refund_amount: float,
    skill_registry: SkillRegistry | None = None,
    tool_router: DynamicToolRouter | None = None,
):
    def render_task(state: dict[str, Any]) -> str:
        return f"{state['task']}\n当前用户 user_id={state['user_id']}；目标订单={state.get('order_no') or '未提供'}"

    return build_react_subagent(
        name="order_agent",
        state_schema=OrderState,
        input_schema=OrderInput,
        output_schema=OrderOutput,
        llm=llm,
        tools=tools,
        skill_registry=skill_registry,
        tool_router=tool_router,
        system_prompt=ORDER_PROMPT,
        render_task=render_task,
        evidence_store=evidence_store,
        guard=make_order_guard(order_reader, max_refund_amount),
        max_tool_rounds=2,       # 写操作最多 2 轮，宁可失败也不要反复尝试
    )
