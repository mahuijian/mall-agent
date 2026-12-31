"""数据分析子 Agent：订单 / 网关流水 / 运营 SQL。只读，内置 SQL 护栏和越权护栏。"""
from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.graph import add_messages

from mall_agent.agent.sql_tools import validate_readonly_sql
from mall_agent.multi_agent.evidence_store import EvidenceStore
from mall_agent.multi_agent.prompts import DATA_PROMPT
from mall_agent.multi_agent.react_subagent import build_react_subagent, reject_all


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
    return reject_all(ai, errors) if errors else None


def build_data_analysis_agent(llm: Any, tools: list[BaseTool], evidence_store: EvidenceStore):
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
        system_prompt=DATA_PROMPT,
        render_task=render_task,
        evidence_store=evidence_store,
        guard=data_guard,
        max_tool_rounds=4,
    )
