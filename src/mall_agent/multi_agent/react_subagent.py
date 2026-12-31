import json
import logging
from typing import Any, Sequence, Callable, Literal, Awaitable

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, ToolMessage, AnyMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.constants import START, END
from langgraph.graph import StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command

from mall_agent.multi_agent.contracts import SubAgentReport
from mall_agent.multi_agent.evidence_store import EvidenceStore
from mall_agent.multi_agent.prompts import SUMMARIZER_PROMPT

# 护栏钩子：返回 None 表示放行；返回 ToolMessage 列表表示拦截并打回给模型
ToolGuard = Callable[[AIMessage, dict[str, Any], RunnableConfig], Awaitable[list[ToolMessage] | None]]

# 每条工具报文送入"压缩器"的最大字符数
TOOL_SNIPPET_CHARS = 1500

logger = logging.getLogger(__name__)


def reject_all(ai: AIMessage, contents: dict[str, str]) -> list[ToolMessage]:
    """为 AIMessage 的【每一个】tool_call 都生成 ToolMessage。

    OpenAI 协议要求：带 tool_calls 的 AIMessage 后面，每个 tool_call_id 都必须有对应的 ToolMessage，
    否则下一次调用模型时直接返回 400。所以同批次没被拦截的调用也要补一条"未执行"。
    """
    return [
        ToolMessage(
            content=contents.get(tc["id"], "[未执行] 同批次存在被拦截的调用，请修正后重新发起"),
            tool_call_id=tc["id"],
            name=tc["name"],
            status="error",
        )
        for tc in ai.tool_calls
    ]


async def _render_transcript(
        agent: str, messages: Sequence[AnyMessage], store: EvidenceStore
) -> tuple[str, list[str]]:
    """把子图私有对话渲染成"执行记录"：原文落证据库，压缩器只看截断片段。"""
    lines: list[str] = []
    refs: list[str] = []
    for m in messages:
        if isinstance(m, ToolMessage):
            raw = m.content if isinstance(m.content, str) else json.dumps(m.content, ensure_ascii=False)
            ref = await store.save(agent=agent, tool_name=m.name or "", content=raw)
            refs.append(ref)
            snippet = raw[:TOOL_SNIPPET_CHARS]
            if len(raw) > TOOL_SNIPPET_CHARS:
                snippet += f" …(已截断，原文 {len(raw)} 字，见 {ref})"
            lines.append(f"[工具 {m.name} 返回 #{ref}] {snippet}")
        elif isinstance(m, AIMessage):
            if m.tool_calls:
                calls = ", ".join(
                    f"{tc['name']}({json.dumps(tc['args'], ensure_ascii=False)})" for tc in m.tool_calls
                )
                lines.append(f"[调用] {calls}")
            if m.content:
                lines.append(f"[推理] {m.content}")
    return "\n".join(lines), refs


def build_react_subagent(*,
                         name: str,
                         state_schema: type,
                         input_schema: type,
                         output_schema: type,
                         llm: Any,
                         tools: Sequence[BaseTool],
                         render_task: Callable[[dict[str, Any]], str],
                         evidence_store: EvidenceStore,
                         system_prompt: str,
                         guard: ToolGuard | None = None,
                         max_tool_rounds: int = 4,
                         ):
    logger.info("构建子图 building react subagent name %s", name)
    tool_list = list(tools)
    llm_with_tools = llm.bind_tools(tool_list)
    summarizer = llm.with_structured_output(SubAgentReport, method="json_mode")

    async def prepare_node(state: dict[str, Any]) -> dict[str, Any]:
        logger.info("子图 %s prepare_node 开始执行", name)
        return {"messages": [SystemMessage(system_prompt), HumanMessage(render_task(state))],
                "tool_rounds": 0,
                }

    async def reason_node(state: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
        logger.info("子图 %s reason_node 开始推理", name)
        ai: AIMessage = await llm_with_tools.ainvoke(state["messages"], config)
        rounds = state.get("tool_rounds", 0) + (1 if ai.tool_calls else 0)
        return {"messages": [ai],
                "tool_rounds": rounds,
                }

    async def reason_after_node(state: dict[str, Any]) -> Literal["guard", "summarize"]:
        last_message = state["messages"][-1]
        if isinstance(last_message, AIMessage) and last_message.tool_calls and state["tool_rounds"] <= max_tool_rounds:
            return "guard"

        return "summarize"

    async def guard_node(state: dict[str, Any], config: RunnableConfig) -> Command[Literal["tools", "reason"]]:
        logger.info("子图 %s guard_node 护栏", name)

        if guard is None:
            return Command(goto="tools")

        blocked = await guard(state["messages"][-1], state, config)
        if blocked:
            return Command(goto="reason", update={"messages": blocked})

        return Command(goto="tools")

    # ---------- 子图出口：把全部过程压缩成 ≤300 字结论 ----------
    async def summarize_node(state: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
        transcript, refs = await _render_transcript(name, state["messages"], evidence_store)

        report: SubAgentReport = await summarizer.ainvoke(
            [
                SystemMessage(SUMMARIZER_PROMPT.format(agent=name)),
                HumanMessage(f"任务：{render_task(state)}\n\n=== 执行记录 ===\n{transcript or '（未调用任何工具）'}"),
            ],
            config,
        )
        report = report.model_copy(update={"agent": name, "evidence_refs": refs}).clipped()

        logger.info("子图 %s summarize_node 出口压缩, report= %s", name, report.model_dump())

        return {"report": report.model_dump()}

    g = StateGraph(state_schema, input_schema=input_schema, output_schema=output_schema)

    g.add_node("prepare", prepare_node)
    g.add_node("reason", reason_node)
    g.add_node("guard", guard_node)
    g.add_node("tools", ToolNode(tool_list, handle_tool_errors=True))
    g.add_node("summarize", summarize_node)

    g.add_edge(START, "prepare")
    g.add_edge("prepare", "reason")
    g.add_conditional_edges("reason", reason_after_node, ["guard", "summarize"])
    g.add_edge("tools", "reason")

    g.add_edge("summarize", END)

    return g.compile(name=name)
