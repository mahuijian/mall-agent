"""数据分析子 Agent：订单 / 网关流水 / 运营 SQL。只读，内置 SQL 护栏和越权护栏。"""
import logging
from collections.abc import Sequence
from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.graph import add_messages

from mall_agent.agent.sql_tools import validate_readonly_sql
from mall_agent.multi_agent.evidence_store import EvidenceStore
from mall_agent.multi_agent.prompts import DATA_PROMPT
from mall_agent.multi_agent.react_subagent import build_react_subagent, merge_active_skills, reject_all
from mall_agent.skills.dynamic_tool_router import DynamicToolRouter
from mall_agent.skills.skill_registry import SkillRegistry

logger = logging.getLogger(__name__)


class DataInput(TypedDict):
    task: str
    user_id: str
    order_no: NotRequired[str | None]


class DataOutput(TypedDict):
    report: dict[str, Any]


class DataState(TypedDict, total=False):
    task: str
    user_id: str
    order_no: str | None
    messages: Annotated[list[AnyMessage], add_messages]
    active_skills: Annotated[list[str], merge_active_skills]  # 记录当前已激活的技能名
    # 当前已经执行了几轮工具调用
    tool_rounds: int
    report: dict[str, Any]


async def data_guard(ai: AIMessage, state: dict[str, Any], config: RunnableConfig) -> list[ToolMessage] | None:
    errors: dict[str, str] = {}
    current_uid = str(state.get("user_id") or "")
    for tc in ai.tool_calls:
        args = tc.get("args") or {}
        if tc["name"] == "query_ops_metrics_sql":
            err = validate_readonly_sql(str(args.get("sql", "")))
            if err:
                errors[tc["id"]] = f"[护栏拦截] {err}"
        elif tc["name"] == "list_orders":
            req_uid = args.get("user_id")
            if current_uid and req_uid is not None and str(req_uid) != current_uid:
                errors[tc["id"]] = f"[护栏拦截] 无权查询其他用户订单，请使用当前 user_id={current_uid}"
    if errors:
        logger.warning("data_guard 拦截非法调用 user_id=%s errors=%s", current_uid, errors)
    return reject_all(ai, errors) if errors else None


def build_data_analysis_agent(
    llm: Any,
    evidence_store: EvidenceStore,
    *,
    tools: Sequence[BaseTool] = (),
    skill_registry: SkillRegistry | None = None,
    tool_router: DynamicToolRouter | None = None,
):
    def render_task(state: dict[str, Any]) -> str:
        return (
            f"{state['task']}\n"
            f"当前登录用户 user_id={state['user_id']}；订单号={state.get('order_no') or '未提供'}"
        )

    return build_react_subagent(
        name="data_agent",
        state_schema=DataState,
        input_schema=DataInput,
        output_schema=DataOutput,
        llm=llm,
        tools=tools,
        skill_registry=skill_registry,
        tool_router=tool_router,
        system_prompt=DATA_PROMPT,
        render_task=render_task,
        evidence_store=evidence_store,
        guard=data_guard,
        max_tool_rounds=4,
    )
