import logging
from langchain_openai import ChatOpenAI

from mall_agent.agent.langgraph_tool import ALL_TOOLS, is_high_risk, RISK_META, TOOLS_BY_NAME
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.types import Command, interrupt

SYSTEM_PROMPT = """你是商城售后智能客服。
- 查询类工具可直接调用；退款/取消订单/发短信属于高危操作，系统会自动提交人工审批，你只需正常发起调用。
- 如果工具返回"[人工驳回]"，必须阅读驳回理由并调整方案，禁止原样重复提交被驳回的操作。
- 金额必须基于 query_order 返回的实付金额计算，不得臆造。"""

MAX_REJECTS = 3

logger = logging.getLogger(__name__)


class MallAgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    user_id: str
    reject_count: int
    # 本轮审批结果：tool_call_id -> {"decision": approve/edit/reject, "reviewer_id": ...}
    approvals: dict[str, dict[str, Any]]


def _last_ai(state: MallAgentState) -> AIMessage:
    for m in reversed(state["messages"]):
        if isinstance(m, AIMessage):
            return m
    raise ValueError("没有AIMessage")


def build_graph(checkpointer, llm: ChatOpenAI):
    if llm is None:
        raise Exception("模型为空")

    llm_with_tools = llm.bind_tools(ALL_TOOLS)

    async def agent_node(state: MallAgentState, config: RunnableConfig):
        ai = await llm_with_tools.ainvoke([SystemMessage(SYSTEM_PROMPT), *state["messages"]], config)
        return {"messages": [ai]}

    async def route_after_agent(state: MallAgentState) -> Literal["human_review", "handoff", "tools", "__end__"]:
        last = state["messages"][-1]
        if not isinstance(last, AIMessage) or not last.tool_calls:
            logger.info("最后的消息非AImessage或者AI工具为空")
            return END
        if state["refuse_count"] > MAX_REJECTS:
            logger.info("审批超过最大次数")
            return "handoff"
        if not any(is_high_risk(tc["name"]) for tc in last.tool_calls):
            logger.info("执行工具")
            return "tools"
        logger.info("人工审批")
        return "human_review"

    async def human_review_node(state: MallAgentState) -> Command[Literal["tools", "agent"]]:
        last = _last_ai(state)
        risky = [tc for tc in last.tool_calls if is_high_risk(tc["name"])]
        payload = {
            "kind": "tool_approval",
            "agent_message": last.content,
            "actions": [
                {
                    "tool_call_id": tc["id"],
                    "tool_name": tc["name"],
                    "args": tc["args"],
                    "risk": RISK_META.get(tc["name"], {"level": "P0", "category": "未登记工具"}),
                    "allowed_decisions": ["approve", "edit", "reject"],
                }
                for tc in risky
            ],
        }
        resume: dict = interrupt(payload)  # ← 首次：冻结并落库；恢复时：直接返回人工决策

        # tool_call_id -> {"decision": approve/edit/reject, "reviewer_id": ...}
        decisions = {d["tool_call_id"]: d for d in resume["decisions"]}
        reviewer_id = resume.get("reviewer_id", "unknown")
        new_calls, feedback_msgs, approvals = [], [], {}
        for tc in last.tool_calls:
            if not is_high_risk(tc["name"]):
                new_calls.append(tc)
                continue
            d = decisions.get(tc["id"]) or {"type": "reject", "feedback": "缺少审批决策，按驳回处理"}
            if d["type"] == "approve":
                new_calls.append(tc)
            if d["type"] == "edit":
                new_calls.append({**tc, "args": d["args"]})  # 用人工修改后的参数替换
            else:
                # 拒绝
                new_calls.append(tc)
                feedback_msgs.append(ToolMessage(
                    content=(
                        f"[人工驳回] 审批人拒绝执行 {tc['name']}，参数 {tc['args']}。"
                        f"驳回理由：{d['feedback']}。请根据理由调整方案，不要原样重复提交。"
                    ),
                    tool_call_id=tc["id"],
                    name=tc["name"],
                    status="error",
                ))
            approvals[tc["id"]] = {"decision": d["type"], "reviewer_id": reviewer_id}

        updated_ai = last.model_copy(update={"tool_calls": new_calls})
        rejected = sum(1 for a in approvals.values() if a["decision"] == "reject")
        has_executable = len(feedback_msgs) < len(new_calls)

        return Command(goto="tools" if has_executable else "agent",
                       update={
                           "messages": [updated_ai, *feedback_msgs],
                           "approvals": approvals,
                           "reject_count": state.get("reject_count", 0) + rejected,
                       }, )

    async def tools_node(state: MallAgentState, config: RunnableConfig) -> dict:
        last = _last_ai(state)
        answered = {m.tool_call_id for m in state["messages"] if isinstance(m, ToolMessage)}
        approvals = state.get("approvals") or {}
        results: list[ToolMessage] = []
        for tc in last.tool_calls:
            if tc["id"] in answered:  # 已被驳回（已有反馈）的调用跳过
                continue
            approval = approvals.get(tc["id"])
            if is_high_risk(tc["name"]) and (approval is None or approval["decision"] == "reject"):
                # 纵深防御：即使路由写错，高危工具没有审批记录也绝不执行
                results.append(ToolMessage("拒绝执行：高危操作未经审批", tool_call_id=tc["id"], status="error"))
                continue
            tool = TOOLS_BY_NAME.get(tc["name"])
            if tool is None:
                results.append(ToolMessage(f"未知工具 {tc['name']}", tool_call_id=tc["id"], status="error"))
                continue
            try:
                # 以 ToolCall 形式调用：InjectedToolCallId 才会被注入，返回值直接是 ToolMessage
                msg: ToolMessage = await tool.ainvoke({**tc, "type": "tool_call"}, config)
            except Exception as e:  # 工具异常转成 ToolMessage 回给模型，而不是让整个图崩掉
                msg = ToolMessage(f"工具执行失败：{e}", tool_call_id=tc["id"], name=tc["name"], status="error")
            if approval and approval["decision"] == "edit":
                msg.content = f"{msg.content}\n（注意：本次调用参数已由人工审批修改为 {tc['args']}）"
            results.append(msg)
        return {"messages": results}

    def handoff_node(state: MallAgentState) -> dict:
        last = _last_ai(state)
        msgs: list[AnyMessage] = [
            ToolMessage("已达驳回上限，转人工处理", tool_call_id=tc["id"], status="error") for tc in last.tool_calls
        ]
        msgs.append(AIMessage("您的问题较为复杂，已为您转接人工客服，请稍候。"))
        return {"messages": msgs}

    g = StateGraph(MallAgentState)
    g.add_node("agent", agent_node)
    g.add_node("human_review", human_review_node)
    g.add_node("tools", tools_node)
    g.add_node("handoff", handoff_node)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route_after_agent, ["tools", "human_review", "handoff", END])
    g.add_edge("tools", "agent")
    g.add_edge("handoff", END)
    # human_review 通过 Command(goto) 跳转，返回类型注解 Command[Literal[...]] 让框架知道可能的去向
    return g.compile(checkpointer=checkpointer)


# def create_ecommerce_graph(checkpointer):
#     g = StateGraph(MallAgentState)
#     g.add_node("agent", agent_node)
#     g.add_node("human_review", human_review_node)
#     g.add_node("tools", tools_node)
#     g.add_node("handoff", handoff_node)
#     g.add_edge(START, "agent")
#     g.add_conditional_edges("agent", route_after_agent, ["tools", "human_review", "handoff", END])
#     g.add_edge("tools", "agent")
#     g.add_edge("handoff", END)
#     # human_review 通过 Command(goto) 跳转，返回类型注解 Command[Literal[...]] 让框架知道可能的去向
#     return g.compile(checkpointer=checkpointer)