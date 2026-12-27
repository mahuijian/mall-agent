import asyncio
import json
import logging
from typing import Any, Literal

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, ToolMessage, AnyMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.constants import END, START
from langgraph.graph import StateGraph
from langgraph.types import Send, Command, interrupt

from mall_agent.agent.langgraph_tool import is_high_risk_tool
from mall_agent.agent.sql_tools import ORDER_NO_REGEX, ERR_CODE_REGEX, validate_readonly_sql, RISK_METADATA
from mall_agent.core.config import get_settings
from mall_agent.models.graph_state import MallGraphState, RouteDecision, RagWorkerInput, DataWorkerInput

logger = logging.getLogger(__name__)

SYNTHESIS_SYSTEM_PROMPT = """你是商城智能客服与线上订单排障专家。
系统已经为你并行收集了【SOP排障手册/售后政策】与【线上订单及支付网关实测数据】（见下方上下文）。
请严格遵守以下工程准则：
1. 事实锚定：所有订单状态、实付金额、网关流水号必须以实测数据为准，严禁臆造。
2. 遵循 SOP：若遇到 ERR_PAY_4002（网关 SUCCESS 但订单 PENDING_PAYMENT），按手册调用 `sync_payment_order_status` 补偿状态，不要盲目退款。
3. 列表查询：当用户查询“我的所有订单”且未提供具体订单号时，请直接调用 `list_orders` 工具查询当前登录用户的订单列表，严禁要求用户手动提供 user_id 或编造订单数据。
4. 高危操作：退款、状态补偿、取消订单无需在文本里询问人工审批员，直接发起对应工具调用，系统护栏与审批流会自动接管。
5. 尊重驳回：若收到 [护栏拦截] 或 [人工驳回]，必须按提示修正参数或调整方案，禁止原样重复提交！"""


def _last_ai_message(state: MallGraphState) -> AIMessage:
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, AIMessage):
            return msg
    raise ValueError("State 中未找到 AIMessage")


def build_mall_graph(mcp_tools: list[BaseTool],
                     checkpointer: AsyncPostgresSaver,
                     router_llm: ChatOpenAI,
                     main_llm: ChatOpenAI, ):
    tools_by_name: dict[str, BaseTool] = {tc.name: tc for tc in mcp_tools}
    llm_with_mcp_tools = main_llm.bind_tools(mcp_tools)

    async def _call_mcp_tool_dict(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        tool = tools_by_name.get(tool_name)
        if tool is None:
            logger.error("tool {} not exist".format(tool_name))
            return {"ok": False, "error": f"远端 MCP Server 未注册工具: {tool_name}"}

        raw_res = await tool.ainvoke(args)
        if isinstance(raw_res, dict):
            return raw_res
        elif isinstance(raw_res, str):
            try:
                return json.loads(raw_res)
            except json.JSONDecodeError:
                return {"ok": True, "text": raw_res}
        else:
            return {"ok": True, "data": raw_res}

    # 入口意图识别
    async def router_node(state: MallGraphState) -> dict[str, Any]:
        user_msg = state["messages"][-1].content
        user_text = user_msg if isinstance(user_msg, str) else str(user_msg)

        order_hit = ORDER_NO_REGEX.search(user_text)
        error_hit = ERR_CODE_REGEX.search(user_text)
        if user_text.startswith("[ALTER]") or (order_hit and error_hit):
            logger.info("问题故障诊断")
            # 诊断或者行动
            decision = RouteDecision(intent="diagnosis_or_action",
                                     order_no=order_hit.group(0).upper() if order_hit.group(0) else None,
                                     error_code=error_hit.group(0).upper() if error_hit.group(0) else None,
                                     rag_query=user_text.replace("[ALERT]", "").strip(), )
        else:
            logger.info("直接进入快速问答")
            # 快速问答
            structured = router_llm.with_structured_output(RouteDecision)
            decision = await structured.ainvoke([
                SystemMessage("你是电商流量网关路由器，请分类用户请求并提取订单号与错误码。"),
                HumanMessage(user_text)
            ])
            # 兜底正则提取，防止小模型漏提标准订单号
            if not decision.order_no and order_hit:
                decision.order_no = order_hit.group(0).upper()

        logger.info("Router 分流结果: intent=%s, order_no=%s, err=%s",
                    decision.intent, decision.order_no, decision.error_code)
        return {
            "intent": decision.intent,
            "extracted_order_no": decision.order_no,
            "extracted_error_code": decision.error_code,
            "rag_query": decision.rag_query,
            "evidences": "__reset__",  # 重置本轮并行证据池
            "order_snapshots": "__reset__",  # 重置本轮订单快照池
            "step_count": 0,
            "reject_count": 0,
            "approvals": {},
        }

    async def route_from_entry(state: MallGraphState) -> Literal["fast_qa"] | list[Send]:
        """路由条件边：要么走快速问答节点，要么通过 Send API 动态并发扇出双路收集节点！"""
        if state["intent"] == "fast_qa":
            return "fast_qa"

        sends: list[Send] = [
            Send(
                "rag_manual_worker",
                {
                    "query": state["rag_query"] or "",
                    "error_code": state.get("extracted_error_code"),
                }
            )
        ]
        # 通过mcp查询日志
        if state.get("extracted_order_no"):
            sends.append(
                Send(
                    "mcp_data_worker",
                    {"order_no": state["extracted_order_no"]},
                )
            )
        return sends

    # 快速咨询节点
    async def fast_qa_node(state: MallGraphState, config: RunnableConfig) -> dict[str, Any]:
        sop_data = await _call_mcp_tool_dict("search_sop_manual",
                                             {"query": state.get("rag_query") or state["messages"][-1].content}, )
        prompt = (
            f"你是商城客服助手。请仅依据以下官方售后规则回答用户问题，简洁明了：\n"
            f"【官方规则】：{json.dumps(sop_data, ensure_ascii=False)}"
        )

        reply = await router_llm.ainvoke([SystemMessage(prompt), *state["messages"]], config)
        return {"messages": [reply]}

    # ---------------- 节点 3a：并行分支 1 —— 检索 RAG 排障手册 ----------------
    async def rag_manual_worker(payload: RagWorkerInput) -> dict[str, Any]:
        logger.info("[并行分支 A] 开始通过 MCP 检索排障手册: query=%s, err=%s", payload["query"], payload["error_code"])
        res = await _call_mcp_tool_dict(
            "search_sop_manual",
            {"query": payload["query"], "error_code": payload["error_code"]},
        )
        return {
            "evidences": [
                {
                    "source": "rag_manual",
                    "content": json.dumps(res, ensure_ascii=False),
                    "raw": res,
                }
            ]
        }

    # ---------------- 节点 3b：并行分支 2 —— 拉取线上订单与支付网关日志 ----------------
    async def mcp_data_worker(payload: DataWorkerInput) -> dict[str, Any]:
        order_no = payload["order_no"]
        logger.info("[并行分支 B] 开始通过 MCP 拉取线上订单与网关流水: order_no=%s", order_no)
        # 分支内部也可进一步用 asyncio.gather 并发调用两个只读 MCP 接口！
        order_res, log_res = await asyncio.gather(
            _call_mcp_tool_dict("get_order_by_order_no", {"order_no": order_no}),
            _call_mcp_tool_dict("get_payment_gateway_logs", {"order_no": order_no}),
        )

        snapshot_update: dict[str, dict[str, Any]] = {}
        if order_res.get("found") and isinstance(order_res.get("order"), dict):
            snapshot_update[order_no] = order_res["order"]

        return {
            "evidences": [
                {
                    "source": "order_snapshot",
                    "content": json.dumps(order_res, ensure_ascii=False),
                    "raw": order_res,
                },
                {
                    "source": "payment_gateway_logs",
                    "content": json.dumps(log_res, ensure_ascii=False),
                    "raw": log_res,
                },
            ],
            "order_snapshots": snapshot_update,
        }

    # ---------------- 节点 4：Fan-in 综合分析与规划节点 ----------------
    async def synthesize_and_plan_node(state: MallGraphState, config: RunnableConfig) -> dict[str, Any]:
        evidence_blocks = "\n".join(f"[{item['source']}: {item['content']}]" for item in state.get("evidences", []))
        current_user_id = (config.get("configurable") or {}).get("user_id") or state.get("user_id") or ""
        user_ctx = f"当前登录用户 user_id: {current_user_id}" if current_user_id else "当前登录用户 user_id: 未知"
        full_system = (
            f"{SYNTHESIS_SYSTEM_PROMPT}\n\n"
            f"=== 当前会话上下文 ===\n{user_ctx}\n\n"
            f"=== 并行预采集的权威上下文证据 ===\n{evidence_blocks or '（暂无预采集证据，可按需调用只读查询工具）'}"
        )

        ai_messages = await llm_with_mcp_tools.ainvoke([SystemMessage(full_system), *state["messages"]], config)
        return {
            "messages": [ai_messages],
            "step_count": state.get("step_count", 0) + 1,
        }

    # ---------------- 节点 5：纯 Python 确定性护栏节点 (Deterministic Guardrails) ----------------
    async def guardrail_node(state: MallGraphState, config: RunnableConfig) -> dict[str, Any]:
        last_ai = _last_ai_message(state)

        agent_setting = get_settings().agent

        if not last_ai.tool_calls:
            return {"guardrail_decision": "end"}

        if state.get("step_count", 0) > agent_setting.max_steps:
            return {
                "guardrail_decision": "handoff",
                "handoff_reason": f"推理步数超过安全上限 ({agent_setting.max_steps} 步)，触发熔断保护",
            }
        if state.get("reject_count", 0) > agent_setting.max_reject_count:
            return {
                "guardrail_decision": "handoff",
                "handoff_reason": f"连续驳回次数达到上限 ({agent_setting.max_reject_count} 次)，转交人工专员",
            }

        soft_error_msgs: list[ToolMessage] = []
        snapshots = state.get("order_snapshots") or {}

        # 逐个校验模型企图调用的 tool_calls
        for tc in last_ai.tool_calls:
            name = tc["name"]
            args = tc.get("args") or {}

            if name not in tools_by_name:
                soft_error_msgs.append(ToolMessage(
                    content=f"[护栏拦截] 工具 '{name}' 不存在，请仅使用已提供的工具清单。",
                    tool_call_id=tc["id"],
                    name=name,
                    status="error",
                ))
                continue
            # 2a. list_orders 用户归属隔离：禁止跨用户查询订单
            if name == "list_orders":
                current_user_id = str((config.get("configurable") or {}).get("user_id") or state.get("user_id") or "")
                req_user_id = args.get("user_id")
                if current_user_id and req_user_id is not None and str(req_user_id) != current_user_id:
                    soft_error_msgs.append(ToolMessage(
                        content=f"[护栏拦截] 无权查询其他用户（{req_user_id}）的订单，请使用当前用户 user_id={current_user_id}。",
                        tool_call_id=tc["id"],
                        name=name,
                        status="error",
                    ))
                    continue
            # 2b. SQL 查询确定性语法与黑名单表校验
            if name == "query_ops_metrics_sql":
                sql_err = validate_readonly_sql(str(args.get("sql", "")))
                if sql_err:
                    if sql_err.startswith("HARD:"):
                        logger.warning("SQL 护栏触发红线阻断: %s", sql_err)
                        return {"guardrail_decision": "handoff", "handoff_reason": sql_err}
                    soft_error_msgs.append(ToolMessage(
                        content=f"[护栏拦截] {sql_err}",
                        tool_call_id=tc["id"],
                        name=name,
                        status="error",
                    ))
                    continue
            if name == "create_refund":

                order_no = str(args.get("order_no", "")).strip().upper()
                amount = float(args.get("amount", 0))

                if amount <= 0:
                    soft_error_msgs.append(ToolMessage(
                        content="[护栏拦截] 退款金额必须大于 0 元。",
                        tool_call_id=tc["id"],
                        name=name,
                        status="error",
                    ))
                    continue

                if amount > agent_setting.max_ai_refund_amount:
                    return {
                        "guardrail_decision": "handoff",
                        "handoff_reason": f"单笔退款 {amount:.2f} 元超过 AI 提审上限 ({agent_setting.max_ai_refund_amount:.2f} 元)，已转高级售后专员处理",
                    }
                # 必须核对确定性订单快照中的实付可退余额（若还未查过该订单快照，先通过 MCP 实时拉取核验！）
                order_info = snapshots.get(order_no)
                if order_info is None:
                    check_res = await _call_mcp_tool_dict("get_order_by_order_no", {"order_no": order_no})
                    if check_res.get("found"):
                        order_info = check_res["order"]
                        snapshots = {**snapshots, order_no: order_info}

                if not order_info:
                    soft_error_msgs.append(ToolMessage(
                        content=f"[护栏拦截] 核验未找到订单 {order_no}，无法发起退款，请先核实订单号。",
                        tool_call_id=tc["id"],
                        name=name,
                        status="error",
                    ))
                    continue

                refundable = round(float(order_info["paid_amount"]) - float(order_info["refunded_amount"]), 2)
                if amount > refundable:
                    soft_error_msgs.append(ToolMessage(
                        content=(
                            f"[护栏拦截] 申请退款金额 ({amount:.2f} 元) 超过该订单实付可退余额 ({refundable:.2f} 元)！"
                            f"请基于实付可退余额重新计算。"
                        ),
                        tool_call_id=tc["id"],
                        name=name,
                        status="error",
                    ))
                    continue
        # 若存在软拦截错误：为了满足 OpenAI 消息协议（AIMessage 的每个 tool_call_id 都必须有对应 ToolMessage），
        # 对同批次未报错的工具补一条“因同批校验未通过暂缓执行”提示，一并打回给模型修正！
        if soft_error_msgs:
            failed_ids = {m.tool_call_id for m in soft_error_msgs}
            for tc in last_ai.tool_calls:
                if tc["id"] not in failed_ids:
                    soft_error_msgs.append(ToolMessage(
                        content="[护栏提示] 因同批次其他工具调用未通过护栏校验，本次调用暂未执行，请修正后重新提交。",
                        tool_call_id=tc["id"],
                        name=tc["name"],
                        status="error",
                    ))
            return {
                "messages": soft_error_msgs,
                "order_snapshots": snapshots,
                "reject_count": state.get("reject_count", 0) + 1,
                "guardrail_decision": "retry_agent",
            }

        # 全部通过确定性护栏！判断是直接调只读 MCP 工具，还是进 HITL 人工审批
        has_high_risk = any(is_high_risk_tool(tc["name"]) for tc in last_ai.tool_calls)
        return {
            "order_snapshots": snapshots,
            "guardrail_decision": "human_review" if has_high_risk else "execute_tools",
        }

    def route_after_guardrail(
            state: MallGraphState,
    ) -> Literal["__end__", "synthesize_and_plan", "handoff", "human_review", "mcp_tools"]:
        decision = state.get("guardrail_decision", "end")
        mapping = {
            "end": END,
            "retry_agent": "synthesize_and_plan",
            "handoff": "handoff",
            "human_review": "human_review",
            "execute_tools": "mcp_tools",
        }
        return mapping[decision]

    # ---------------- 节点 6：高危操作 HITL 人工审批  ----------------
    async def human_review_node(
            state: MallGraphState,
    ) -> Command[Literal["mcp_tools", "synthesize_and_plan"]]:
        last_ai = _last_ai_message(state)
        risky_calls = [tc for tc in last_ai.tool_calls if is_high_risk_tool(tc["name"])]

        approval_payload = {
            "kind": "mcp_high_risk_approval",
            "agent_plan": last_ai.content,
            "order_context": state.get("order_snapshots", {}),
            "pending_actions": [
                {
                    "tool_call_id": tc["id"],
                    "tool_name": tc["name"],
                    "args": tc["args"],
                    "risk": RISK_METADATA.get(tc["name"], {"level": "P0", "category": "未登记远端MCP工具"}),
                    "allowed_decisions": ["approve", "edit", "reject"],
                }
                for tc in risky_calls
            ],
        }

        # 首次执行到此：图状态通过 Postgres Checkpointer 持久化冻结，并把 approval_payload 抛给前端审批台；
        # 客服主管点击审批调用 Command(resume=...) 时，interrupt() 直接返回人工提交的决策字典！
        resume_data: dict[str, Any] = interrupt(approval_payload)

        decisions_by_id = {d["tool_call_id"]: d for d in resume_data.get("decisions", [])}
        reviewer_id = resume_data.get("reviewer_id", "supervisor_01")

        updated_calls: list[dict[str, Any]] = []
        reject_feedbacks: list[ToolMessage] = []
        approvals: dict[str, dict[str, Any]] = dict(state.get("approvals") or {})

        for tc in last_ai.tool_calls:
            if not is_high_risk_tool(tc["name"]):
                updated_calls.append(tc)
                continue

            d = decisions_by_id.get(tc["id"]) or {"type": "reject", "feedback": "未提供审批意见，默认驳回"}
            decision_type = d["type"]

            if decision_type == "approve":
                updated_calls.append(tc)
            elif decision_type == "edit":
                # 用审批人修正后的参数（如把退款 199 元改为 150 元）替换原 tool_call 参数
                updated_calls.append({**tc, "args": d["args"]})
            else:
                updated_calls.append(tc)
                reject_feedbacks.append(ToolMessage(
                    content=(
                        f"[人工驳回] 审批人({reviewer_id})拒绝执行远端工具 {tc['name']}，原参数 {tc['args']}。"
                        f"驳回原因：{d.get('feedback', '不符合售后规范')}。请按驳回意见调整处理方案。"
                    ),
                    tool_call_id=tc["id"],
                    name=tc["name"],
                    status="error",
                ))
            approvals[tc["id"]] = {"decision": decision_type, "reviewer_id": reviewer_id}

        # 借助 add_messages 按相同 message.id 原地更新 AIMessage（写入人工 edit 后的新参数）
        patched_ai = last_ai.model_copy(update={"tool_calls": updated_calls})
        reject_num = sum(1 for item in approvals.values() if item["decision"] == "reject")
        has_executable = len(reject_feedbacks) < len(updated_calls)

        return Command(
            goto="mcp_tools" if has_executable else "synthesize_and_plan",
            update={
                "messages": [patched_ai, *reject_feedbacks],
                "approvals": approvals,
                "reject_count": state.get("reject_count", 0) + reject_num,
            },
        )

    # ---------------- 节点 7：动态 HTTP MCP 工具执行器（含纵深防御二次校验） ----------------
    async def mcp_tool_node(state: MallGraphState, config: RunnableConfig) -> dict[str, Any]:
        last_ai = _last_ai_message(state)
        already_answered_ids = {
            m.tool_call_id for m in state.get("messages", []) if isinstance(m, ToolMessage)
        }
        approvals = state.get("approvals") or {}
        tool_messages: list[ToolMessage] = []

        for tc in last_ai.tool_calls:
            if tc["id"] in already_answered_ids:
                continue  # 跳过已在人工审批阶段被驳回并写入反馈的调用

            # 纵深防御（Defense in Depth）：即便上游路由写出了 Bug，高危工具没有人工批准凭证也绝不发 HTTP 请求！
            if is_high_risk_tool(tc["name"]):
                record = approvals.get(tc["id"])
                if not record or record["decision"] not in ("approve", "edit"):
                    tool_messages.append(ToolMessage(
                        content="安全阻断：高危 MCP 操作缺少有效人工审批记录，拒绝发起远程调用。",
                        tool_call_id=tc["id"],
                        name=tc["name"],
                        status="error",
                    ))
                    continue

            mcp_tool = tools_by_name[tc["name"]]
            try:
                # 通过 HTTP 调用远端独立运行的 MCP Server！
                result = await mcp_tool.ainvoke(tc["args"], config)
                content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
                if approvals.get(tc["id"], {}).get("decision") == "edit":
                    content += f"\n（系统备注：本次执行参数已由审批人修改为 {tc['args']}）"
                tool_messages.append(ToolMessage(
                    content=content,
                    tool_call_id=tc["id"],
                    name=tc["name"],
                    status="success",
                ))
            except Exception as exc:
                logger.exception("调用远端 MCP 工具 [%s] 异常", tc["name"])
                tool_messages.append(ToolMessage(
                    content=f"远端 MCP 服务调用失败: {exc}",
                    tool_call_id=tc["id"],
                    name=tc["name"],
                    status="error",
                ))

        return {"messages": tool_messages}

    # ---------------- 节点 8：转人工兜底与安全熔断节点 ----------------
    def handoff_node(state: MallGraphState) -> dict[str, Any]:
        reason = state.get("handoff_reason") or "复杂售后诉求升级人工"
        last_ai = _last_ai_message(state)
        answered = {m.tool_call_id for m in state.get("messages", []) if isinstance(m, ToolMessage)}

        # 必须为未闭合的 tool_calls 补齐 ToolMessage，否则后续该 thread_id 继续对话时 OpenAI 会报 400 错误！
        cleanup_msgs: list[AnyMessage] = [
            ToolMessage(
                content=f"[已熔断转人工] {reason}",
                tool_call_id=tc["id"],
                name=tc["name"],
                status="error",
            )
            for tc in (last_ai.tool_calls or [])
            if tc["id"] not in answered
        ]
        cleanup_msgs.append(AIMessage(
            content=f"当前请求已触发安全与服务升级保护（原因：{reason}），已为您生成工单并转接高级人工专员处理。"
        ))
        return {"messages": cleanup_msgs}

    # ---------------- 组装完整 StateGraph ----------------
    g = StateGraph(MallGraphState)
    g.add_node("router", router_node)
    g.add_node("fast_qa", fast_qa_node)
    g.add_node("rag_manual_worker", rag_manual_worker)
    g.add_node("mcp_data_worker", mcp_data_worker)
    g.add_node("synthesize_and_plan", synthesize_and_plan_node)
    g.add_node("guardrail", guardrail_node)
    g.add_node("human_review", human_review_node)
    g.add_node("mcp_tools", mcp_tool_node)
    g.add_node("handoff", handoff_node)

    g.add_edge(START, "router")
    # Router 动态分流：既支持跳单一节点 'fast_qa'，也支持返回 list[Send] 并行扇出！
    g.add_conditional_edges(
        "router",
        route_from_entry,
        ["fast_qa", "rag_manual_worker", "mcp_data_worker"],
    )
    g.add_edge("fast_qa", END)

    # Fan-in 汇聚边：LangGraph 会等待当前超步中所有被 Send 激活的并行分支全部完成后，再进入 synthesize_and_plan
    g.add_edge("rag_manual_worker", "synthesize_and_plan")
    g.add_edge("mcp_data_worker", "synthesize_and_plan")

    g.add_edge("synthesize_and_plan", "guardrail")
    g.add_conditional_edges(
        "guardrail",
        route_after_guardrail,
        [END, "synthesize_and_plan", "handoff", "human_review", "mcp_tools"],
    )
    # human_review 通过返回 Command[Literal["mcp_tools", "synthesize_and_plan"]] 自动声明跳转边
    g.add_edge("mcp_tools", "synthesize_and_plan")
    g.add_edge("handoff", END)

    return g.compile(checkpointer=checkpointer)
