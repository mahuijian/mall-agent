import json
import logging
from typing import Any, Sequence, Callable, Literal, Awaitable

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, ToolMessage, AnyMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.config import get_stream_writer
from langgraph.constants import START, END
from langgraph.graph import StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command

from mall_agent.multi_agent.contracts import SubAgentReport
from mall_agent.multi_agent.evidence_store import EvidenceStore
from mall_agent.multi_agent.prompts import SUMMARIZER_PROMPT
from mall_agent.skills.dynamic_tool_router import DynamicToolRouter
from mall_agent.skills.skill_registry import SkillRegistry

# 护栏钩子：返回 None 表示放行；返回 ToolMessage 列表表示拦截并打回给模型
ToolGuard = Callable[[AIMessage, dict[str, Any], RunnableConfig], Awaitable[list[ToolMessage] | None]]

# 每条工具报文送入"压缩器"的最大字符数
TOOL_SNIPPET_CHARS = 1500

LOAD_SKILL_TOOL_NAME = "load_skill"

logger = logging.getLogger(__name__)


def merge_active_skills(
    existing: list[str] | None,
    update: list[str] | Literal["__reset__"] | None,
) -> list[str]:
    """State Reducer：去重累积当前子图轮次内已按需激活的技能名称；支持 __reset__ 清空。"""
    if update == "__reset__":
        return []
    merged = list(existing or [])
    for s in update or []:
        if s not in merged:
            merged.append(s)
    return merged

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
                         skill_registry: SkillRegistry | None = None,
                         tool_router: DynamicToolRouter | None = None,
                         top_k_tools: int = 4,
                         evidence_store: EvidenceStore,
                         system_prompt: str,
                         guard: ToolGuard | None = None,
                         max_tool_rounds: int = 4,
                         ):
    logger.info("构建子图 building react subagent name %s", name)
    # tool_list = list(tools)
    # llm_with_tools = llm.bind_tools(tool_list)
    summarizer = llm.with_structured_output(SubAgentReport, method="json_mode")

    # 判断当前子 Agent 是否有可见的专项技能，若有则为其创建专属 load_skill 元工具
    visible_skills = skill_registry.list_skills_for_agent(name) if skill_registry else []
    meta_tools: list[BaseTool] = []
    if skill_registry and visible_skills:
        def _noop_load(skill_name: str) -> str:
            return skill_registry.load_skill_body(skill_name, agent_name=name)

        meta_tools.append(
            StructuredTool.from_function(
                func=_noop_load,
                name=LOAD_SKILL_TOOL_NAME,
                description=(
                    "按需激活并加载指定专项技能的完整 SKILL.md 排障/操作 SOP 手册与专属 MCP 工具。"
                    f"可选 skill_name: {[m.name for m in visible_skills]}"
                ),
            )
        )
    # 🟢 L1 常驻 System Prompt = 原有基础职责提示词 + 极简技能目录（无正文！）
    l1_system_prompt = system_prompt + (
        skill_registry.render_l1_prompt_block(name) if skill_registry else ""
    )

    async def prepare_node(state: dict[str, Any]) -> dict[str, Any]:
        logger.info("子图 %s prepare_node 开始执行", name)
        return {
            "messages": [SystemMessage(l1_system_prompt), HumanMessage(render_task(state))],
            "tool_rounds": 0,
            "active_skills": "__reset__",
        }

    async def reason_node(state: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
        active_skills: list[str] = state.get("active_skills") or []
        # 🔵 核心升级：每轮推理前动态筛选并 bind_tools！
        if tool_router is not None:
            round_tools = tool_router.select_tools_for_turn(
                agent_name=name,
                task_query=render_task(state),
                active_skills=active_skills,
                meta_tools=meta_tools,
                top_k=top_k_tools,
            )
        else:
            round_tools = [*meta_tools, *tools]

        logger.info(
            "子图[%s] reason_node active_skills=%s 动态绑定工具(%d)=%s",
            name,
            active_skills,
            len(round_tools),
            [t.name for t in round_tools],
        )

        dynamic_llm = llm.bind_tools(round_tools) if round_tools else llm
        ai: AIMessage = await dynamic_llm.ainvoke(state["messages"], config)

        # 仅当调用了真正的业务工具（非单纯 load_skill）时才累加业务 tool_rounds
        has_business_call = any(tc["name"] != LOAD_SKILL_TOOL_NAME for tc in (ai.tool_calls or []))

        rounds = state.get("tool_rounds", 0) + (1 if has_business_call else 0)
        return {"messages": [ai],
                "tool_rounds": rounds,
                }

    async def reason_after_node(state: dict[str, Any]) -> Literal["skill_loader", "guard", "summarize"]:
        last_message = state["messages"][-1]
        if not (isinstance(last_message, AIMessage) and last_message.tool_calls):
            return "summarize"

        # 若本轮包含 load_skill 调用，优先进入 skill_loader 激活 SOP（不消耗业务轮次）
        if any(tc["name"] == LOAD_SKILL_TOOL_NAME for tc in last_message.tool_calls):
            return "skill_loader"

        if state.get("tool_rounds", 0) <= max_tool_rounds:
            return "guard"
        return "summarize"
        #
        #
        # if isinstance(last_message, AIMessage) and last_message.tool_calls and state["tool_rounds"] <= max_tool_rounds:
        #     return "guard"
        #
        # return "summarize"

    async def skill_loader_node(state: dict[str, Any]) -> dict[str, Any]:
        """🟠 L2 按需激活节点：读取本地 SKILL.md 全文并更新 active_skills 状态。"""
        last: AIMessage = state["messages"][-1]
        out_msgs: list[ToolMessage] = []
        newly_loaded: list[str] = []

        for tc in last.tool_calls:
            if tc["name"] == LOAD_SKILL_TOOL_NAME and skill_registry is not None:
                s_name = str((tc.get("args") or {}).get("skill_name") or "").strip()
                meta = skill_registry.get_metadata(s_name, agent_name=name)
                body = skill_registry.load_skill_body(s_name, agent_name=name)
                if meta is not None:
                    newly_loaded.append(s_name)
                    logger.info("🟠 子图[%s] 已按需激活技能 '%s'，解锁工具=%s", name, s_name, meta.required_tools)
                    try:
                        writer = get_stream_writer()
                        writer({
                            "stage": "skill_loaded",
                            "agent": name,
                            "skill": s_name,
                            "required_tools": list(meta.required_tools),
                        })
                    except RuntimeError:
                        pass
                    content = (
                        f"[技能 '{s_name}' 已激活，专属工具已挂载到下一轮]\n"
                        f"请严格遵循以下 SOP 步骤与红线执行：\n\n{body}"
                    )
                else:
                    content = body
                out_msgs.append(ToolMessage(content=content, tool_call_id=tc["id"], name=tc["name"]))
            else:
                # 若模型在同一批次同时发起了 load_skill 和业务工具，强制要求它看完 SOP 再调业务工具！
                out_msgs.append(
                    ToolMessage(
                        content="[延后执行] 请先阅读刚刚加载的 SKILL.md SOP 红线，下一轮再发起符合规范的业务工具调用。",
                        tool_call_id=tc["id"],
                        name=tc["name"],
                    )
                )

        return {"messages": out_msgs, "active_skills": newly_loaded}

    async def guard_node(state: dict[str, Any], config: RunnableConfig) -> Command[Literal["tools", "reason"]]:
        logger.info("子图 %s guard_node 护栏", name)

        if guard is None:
            return Command(goto="tools")

        blocked = await guard(state["messages"][-1], state, config)
        if blocked:
            return Command(goto="reason", update={"messages": blocked})

        return Command(goto="tools")

    # 动态工具执行池：涵盖路由器纳管的当前子 Agent 域全部合法工具
    if tool_router is not None:
        executable_tools = [
            entry.tool
            for entry in tool_router._catalog.values()
            if tool_router._allowed_for_agent(name, entry)
        ]
    else:
        executable_tools = list(tools)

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
    g.add_node("skill_loader", skill_loader_node)
    # g.add_node("tools", ToolNode(tool_list, handle_tool_errors=True))
    g.add_node("tools", ToolNode(executable_tools, handle_tool_errors=True))
    g.add_node("summarize", summarize_node)

    g.add_edge(START, "prepare")
    g.add_edge("prepare", "reason")
    g.add_conditional_edges("reason", reason_after_node, ["skill_loader", "guard", "summarize"])
    g.add_edge("skill_loader", "reason")
    g.add_edge("tools", "reason")

    g.add_edge("summarize", END)

    return g.compile(name=name)
