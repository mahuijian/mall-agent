# ---------------- 主图构建 ----------------
import logging
from typing import Any, Literal, Callable

from langchain_core.messages import AnyMessage, SystemMessage, AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.constants import START, END
from langgraph.errors import GraphBubbleUp
from langgraph.graph import StateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command
from pydantic import BaseModel, Field

from mall_agent.agent.sql_tools import ORDER_NO_REGEX, ERR_CODE_REGEX
from mall_agent.memory.long_term.manager import LongTermMemoryManager
from mall_agent.models.supervisor_state import SupervisorState
from mall_agent.multi_agent.contracts import SubAgentReport
from mall_agent.multi_agent.prompts import SUPERVISOR_PROMPT, RESPOND_PROMPT

logger = logging.getLogger(__name__)

AgentName = Literal["knowledge_agent", "data_agent", "order_agent"]


class SupervisorDecision(BaseModel):
    next: Literal["knowledge_agent", "data_agent", "order_agent", "finish", "handoff_human"]
    task: str = Field(default="", description="派给下属的自包含任务：写清订单号、错误码、要做什么")
    reason: str = Field(default="", description="路由理由，不超过 50 字")


# ---------------- 工具函数 ----------------
def _text(msg: AnyMessage) -> str:
    return msg.content if isinstance(msg.content, str) else str(msg.content)


def _render_reports(state: SupervisorState) -> str:
    reports = state.get("reports") or []
    return "\n".join(SubAgentReport.model_validate(r).render() for r in reports) or "（本轮暂无）"


def _dialogue(messages: list[AnyMessage], keep_turns: int = 6) -> list[AnyMessage]:
    """纵深防御：主管只看 Human 和"不带 tool_calls 的 AI"，再截断最近 N 轮。"""
    clean = [m for m in messages
             if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and not m.tool_calls)]
    return clean[-keep_turns * 2:]


def _make_adapter(name: AgentName, subgraph: Any, build_input: Callable[[SupervisorState], dict[str, Any]]):
    """防腐层适配器：父 State → 子图入参；子图出参 → 父 State。"""

    async def adapter(state: SupervisorState) -> dict[str, Any]:
        try:
            # Python 3.11+ 的 async 场景下，RunnableConfig 会通过 contextvars 自动传给子图
            out = await subgraph.ainvoke(build_input(state))
            report = out["report"]
            logger.info("子图报告 %s", report)
        except GraphBubbleUp:
            logger.info("子 Agent 挂起")
            raise  # ★ interrupt / Command.PARENT 必须放行，不能吞掉！
        except Exception as exc:  # 子 Agent 故障降级为 failed 结论，不拖垮主图
            logger.exception("子 Agent %s 执行异常", name)
            report = SubAgentReport(
                agent=name, status="failed", conclusion=f"子 Agent 执行异常：{type(exc).__name__}"
            ).model_dump()
        return {"reports": [report]}

    adapter.__name__ = f"{name}_adapter"
    return adapter


def build_supervisor_graph(*,
                           router_llm: Any,
                           main_llm: Any,
                           knowledge_graph: Any,
                           data_graph: Any,
                           order_graph: Any,
                           checkpointer: Any = None,
                           max_steps: int = 6,
                           store: BaseStore | None = None, ):
    decider = router_llm.with_structured_output(SupervisorDecision, method="json_mode")  # ★ 主管不 bind_tools

    async def intake(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
        text = _text(state["messages"][-1])
        order_hit, err_hit = ORDER_NO_REGEX.search(text), ERR_CODE_REGEX.search(text)
        cfg = config.get("configurable") or {}
        tenant_id = str(cfg.get("tenant_id") or state.get("tenant_id") or "8888")
        user_id = str(cfg.get("user_id") or state.get("user_id") or "")

        # 会话入口低延迟检索 Top-3 长期记忆（~20ms，不调大模型）
        long_context = "(未启用长期记忆)"
        if store is not None and user_id:
            long_context = await LongTermMemoryManager.recall_from_store(
                store=store,
                user_id=user_id,
                tenant_id=tenant_id,
                query=text
            )

        return {
            "tenant_id": tenant_id,
            "user_id": user_id,
            "long_term_memory": long_context,
            "order_no": order_hit.group(0).upper() if order_hit else state.get("order_no"),  # 订单号跨轮继承
            "error_code": err_hit.group(0).upper() if err_hit else None,
            "reports": "__reset__",
            "supervisor_steps": 0,
            "handoff_reason": None,
        }

    async def supervisor(
            state: SupervisorState, config: RunnableConfig
    ) -> Command[Literal["knowledge_agent", "data_agent", "order_agent", "respond", "handoff_human"]]:
        steps = state.get("supervisor_steps", 0)
        if steps >= max_steps:
            return Command(goto="handoff_human", update={"handoff_reason": f"调度超过 {max_steps} 步，触发熔断"})

        system = SUPERVISOR_PROMPT.format(
            user_id=state.get("user_id") or "未知",
            order_no=state.get("order_no") or "未提供",
            error_code=state.get("error_code") or "无",
            reports=_render_reports(state),
        )
        ltm_block = state.get("long_term_memory")
        if ltm_block:
            system = f"{system}\n\n=== 跨会话长期记忆 ===\n{ltm_block}"
        decision: SupervisorDecision = await decider.ainvoke(
            [SystemMessage(system), *_dialogue(state["messages"])], config
        )
        logger.info("主图[supervisor] step=%d next=%s reason=%s", steps + 1, decision.next, decision.reason)

        goto = "respond" if decision.next == "finish" else decision.next
        update: dict[str, Any] = {"pending_task": decision.task, "supervisor_steps": steps + 1}
        if goto == "handoff_human":
            update["handoff_reason"] = decision.reason
        return Command(goto=goto, update=update)

    async def respond(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
        sys_prompt = RESPOND_PROMPT.format(reports=_render_reports(state))
        ltm_block = state.get("long_term_memory")
        if ltm_block:
            sys_prompt = f"{sys_prompt}\n\n=== 跨会话长期记忆（请遵循用户偏好）===\n{ltm_block}"
        reply = await main_llm.ainvoke(
            [SystemMessage(sys_prompt), *_dialogue(state["messages"])],
            config,
        )
        # 重新包一层 AIMessage：保证进入主 messages 的消息一定不带 tool_calls
        return {"messages": [AIMessage(content=_text(reply))]}

    def handoff_human(state: SupervisorState) -> dict[str, Any]:
        reason = state.get("handoff_reason") or "需要人工处理"
        return {"messages": [AIMessage(content=f"您的问题已转交人工专员处理（{reason}），请稍候。")]}

    # ---------- 父 → 子 入参映射（每个子图只拿到自己需要的字段）----------
    knowledge_node = _make_adapter(
        "knowledge_agent",
        knowledge_graph,
        lambda s: {
            "task": s.get("pending_task", ""),
            "error_code": s.get("error_code"),
        },
    )
    data_node = _make_adapter(
        "data_agent",
        data_graph,
        lambda s: {
            "task": s.get("pending_task", ""), "user_id": s.get("user_id", ""), "order_no": s.get("order_no"),
        }
    )
    order_node = _make_adapter(
        "order_agent",
        order_graph,
        lambda s: {
            "task": s.get("pending_task", ""), "user_id": s.get("user_id", ""), "order_no": s.get("order_no"),
        }
    )

    g = StateGraph(SupervisorState)
    g.add_node("intake", intake)
    g.add_node("supervisor", supervisor)
    g.add_node("knowledge_agent", knowledge_node)
    g.add_node("data_agent", data_node)
    g.add_node("order_agent", order_node)
    g.add_node("respond", respond)
    g.add_node("handoff_human", handoff_human)

    g.add_edge(START, "intake")  # ▶ 唯一入口
    g.add_edge("intake", "supervisor")
    for worker in ("knowledge_agent", "data_agent", "order_agent"):
        g.add_edge(worker, "supervisor")  # 子 Agent 做完一律回到主管
    g.add_edge("respond", END)  # ■ 出口 1
    g.add_edge("handoff_human", END)  # ■ 出口 2
    # supervisor 的出边由 Command[Literal[...]] 注解自动声明，不需要 add_conditional_edges

    return g.compile(checkpointer=checkpointer, store=store)
