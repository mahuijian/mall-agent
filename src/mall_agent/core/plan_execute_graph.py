import json
import logging
from typing import Any, Literal

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, ToolMessage
from langchain_core.tools import BaseTool, ToolException
from langchain_openai import ChatOpenAI
from langgraph.constants import START, END
from langgraph.graph import StateGraph

from mall_agent.agent.audit_validators import is_upstream_infra_error, deterministic_static_check
from mall_agent.agent.plan_prompts import PLANNER_SYSTEM_PROMPT, EXECUTOR_SYSTEM_PROMPT, VERIFIER_RUBRIC_PROMPT, \
    REPLANNER_SYSTEM_PROMPT
from mall_agent.models.PlanExecuteState import PlanExecuteState, Plan, Step, VerificationResult, ReplanDecision

logger = logging.getLogger(__name__)


def _reject_or_circuit_break(
        step: Step, draft: str, critique: str, rev: int, max_rev: int
) -> dict[str, Any]:
    """⚠️ 工程底线：硬性 max_revisions 熔断保护，超限携带降级告警强制放行，严禁死循环烧钱。"""
    if rev + 1 > max_rev:
        warning_banner = (
            f"\n\n> ⚠️ **[系统风控降级告警]**：本步骤已连续自纠错 {max_rev} 次仍未完全通过审计护栏，"
            f"已触发 `max_revisions` 硬熔断停止重试并转人工复核。遗留审查意见：\n> {critique}\n"
        )
        logger.warning("[CircuitBreaker] Step %s 触达最大修正上限 (%s 次)，强制降级放行", step.step_id, max_rev)
        return {
            "past_steps": [{
                "step_id": step.step_id,
                "description": step.description,
                "status": "DEGRADED_PASS",
                "result": draft + warning_banner,
            }],
            "current_error_type": "NONE",
            "revision_count": 0,
            "critique_feedback": "",
        }

    logger.info("[Verifier] Step %s 打回重做 (%s/%s)", step.step_id, rev + 1, max_rev)
    return {
        "current_error_type": "QUALITY_DEFECT",
        "revision_count": rev + 1,
        "critique_feedback": critique,
    }


def build_plan_execute_graph(mcp_tools: list[BaseTool],
                             planner_llm: ChatOpenAI,
                             executor_llm: ChatOpenAI,
                             *,
                             inject_sql_fault: bool = False, ):
    tool_descriptions = "\n".join(f"- {mc.name}: {mc.description}" for mc in mcp_tools)

    tools_by_name: dict[str, BaseTool] = {t.name: t for t in mcp_tools}

    # 全局规划器
    async def planner_node(state: PlanExecuteState) -> dict[str, Any]:
        structured_planner = planner_llm.with_structured_output(Plan)
        plan: Plan = await structured_planner.ainvoke(
            [SystemMessage(PLANNER_SYSTEM_PROMPT.format(tool_descriptions=tool_descriptions)),
             HumanMessage(state["task"]), ])
        logger.info("[Planner] 生成初始计划共 %d 步: %s", len(plan.steps), [s.description for s in plan.steps])

        return {
            "plan": plan.steps, "revision_count": 0, "critique_feedback": ""
        }

    # 节点 2：单步异步执行器 (StepExecutor)
    async def step_executor_node(state: PlanExecuteState) -> dict[str, Any]:
        current_step = state["plan"][0]
        rev = state.get("revision_count", 0)
        feedback = state.get("critique_feedback", "")
        logger.info("[StepExecutor] 开始执行 Step %d (修正轮次=%d): %s", current_step.step_id, rev,
                    current_step.description)

        history_ctx = "\n".join(
            f"- [Step {p['step_id']} | {p['status']}]: {p['result']}" for p in state.get("past_steps", [])
        ) or "暂无前序步骤结果"

        revision_block = (
            f"\n\n⚠️ 【上轮审查未通过（第 {rev}/{state['max_revisions']} 次修正），请按以下意见整改】：\n"
            f"{feedback}\n\n上一轮草稿：\n{state.get('current_draft', '')}"
            if (rev > 0 and feedback)
            else ""
        )

        messages: list[Any] = [
            SystemMessage(EXECUTOR_SYSTEM_PROMPT),
            HumanMessage(
                f"全局任务目标：{state['task']}\n\n"
                f"前序已获取的实测事实：\n{history_ctx}\n\n"
                f"当前唯一待执行步骤：【Step {current_step.step_id}: {current_step.description}】"
                f"{revision_block}"
            ),
        ]

        for _ in range(4):
            ai_msg: AIMessage = await executor_llm.ainvoke(messages)
            if not ai_msg.tool_calls:
                return {
                    "current_step": current_step,
                    "current_draft": str(ai_msg.content),
                    "current_error_type": "NONE",
                }
            for tc in ai_msg.tool_calls:
                t_name, t_args = tc["name"], tc.get("args") or {}
                logger.info("[MCP Call] %s(%s)", t_name, json.dumps(t_args, ensure_ascii=False))

                try:
                    # 故障演练开关：无需改动 8090 服务端即可模拟 MCP ToolError (isError=True)
                    if inject_sql_fault and t_name == "query_ops_metrics_sql":
                        raise ToolException("[UPSTREAM_UNAVAILABLE] 统计视图服务查询超时 (>10.0s)")

                    mcp_tool = tools_by_name.get(t_name)
                    if mcp_tool is None:
                        raise ToolException(f"[INVALID_TOOL] 未挂载工具: {t_name}")

                    raw_res = await mcp_tool.ainvoke(t_args)

                except ToolException as exc:
                    err_str = str(exc)
                    is_infra, detail = is_upstream_infra_error(err_str)
                    if is_infra:
                        logger.warning("[MCP Infra Fault] %s 触发下游数据源不可用: %s", t_name, detail)
                        return {
                            "current_step": current_step,
                            "current_draft": detail,
                            "current_error_type": "INFRA_ERROR",
                        }
                    # 普通参数校验错误：写回 ToolMessage 让当前 Executor 修正参数
                    messages.append(ToolMessage(content=err_str, tool_call_id=tc["id"], name=t_name, status="error"))
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.exception("[MCP Transport Error] 调用远端 MCP 服务网络异常")
                    return {
                        "current_step": current_step,
                        "current_draft": f"[UPSTREAM_UNAVAILABLE] 远端 MCP 通信异常: {exc}",
                        "current_error_type": "INFRA_ERROR",
                    }

                # 向下兼容：检查现有 mall-mcp-server 返回的 {"ok": False, "error": "...超时..."} 信封
                is_infra, normalized_str = is_upstream_infra_error(raw_res)
                if is_infra:
                    logger.warning("[MCP Downstream Fault] %s 返回下游不可用信封: %s", t_name, normalized_str)
                    return {
                        "current_step": current_step,
                        "current_draft": normalized_str,
                        "current_error_type": "INFRA_ERROR",
                    }

                messages.append(ToolMessage(content=normalized_str, tool_call_id=tc["id"], name=t_name))

        summary = await executor_llm.ainvoke([*messages, HumanMessage("请基于上述工具返回结果总结本步骤结论。")])
        return {"current_step": current_step, "current_draft": str(summary.content), "current_error_type": "NONE"}

    # 节点 3：独立审查器 (Verifier)
    async def verifier_node(state: PlanExecuteState) -> dict[str, Any]:

        step = state["current_step"]
        assert step is not None
        draft, rev, max_rev = state["current_draft"], state["revision_count"], state["max_revisions"]

        # 1. 外部基础设施故障：跳过文案重写，直接归档移交 Replanner 切换备选链路
        if state["current_error_type"] == "INFRA_ERROR":
            return {
                "past_steps": [{
                    "step_id": step.step_id,
                    "description": step.description,
                    "status": "FAILED_INFRA",
                    "result": draft,
                }],
                "revision_count": 0,
                "critique_feedback": "",
            }

        # 2. 第一道防线：纯 Python 确定性静态校验
        static_errors = deterministic_static_check(draft, step.is_final_report)
        if static_errors:
            critique = "静态合规护栏拦截：\n" + "\n".join(f"- {e}" for e in static_errors)
            return _reject_or_circuit_break(step, draft, critique, rev, max_rev)

        # 3. 第二道防线：独立强模型 Rubric 评分审查（仅针对最终交付报告）
        if step.is_final_report:
            evaluator = planner_llm.with_structured_output(VerificationResult)
            verdict: VerificationResult = await evaluator.ainvoke([
                SystemMessage(VERIFIER_RUBRIC_PROMPT),
                HumanMessage(f"待审排障报告草稿：\n{draft}"),
            ])
            logger.info("[Verifier Rubric] score=%d passed=%s", verdict.score, verdict.passed)
            if not verdict.passed:
                return _reject_or_circuit_break(
                    step, draft, f"Rubric 审查未达标 ({verdict.score}分): {verdict.critique}", rev, max_rev
                )

        return {
            "past_steps": [{
                "step_id": step.step_id,
                "description": step.description,
                "status": "SUCCESS",
                "result": draft,
            }],
            "current_error_type": "NONE",
            "revision_count": 0,
            "critique_feedback": "",
        }

    # ---------------- 节点 4：动态重规划器 (Replanner) ----------------
    async def replanner_node(state: PlanExecuteState) -> dict[str, Any]:
        remaining_plan = state["plan"][1:]
        history_str = "\n".join(
            f"Step {p['step_id']} [{p['status']}] ({p['description']}):\n{p['result']}\n"
            for p in state["past_steps"]
        )
        remaining_str = "\n".join(
            f"Step {s.step_id}: {s.description} (is_final_report={s.is_final_report})" for s in remaining_plan
        ) or "无剩余步骤"

        structured_replanner = planner_llm.with_structured_output(ReplanDecision)
        decision: ReplanDecision = await structured_replanner.ainvoke([
            SystemMessage(REPLANNER_SYSTEM_PROMPT.format(tool_descriptions=tool_descriptions)),
            HumanMessage(
                f"用户原始目标：{state['task']}\n\n"
                f"已执行步骤历史：\n{history_str}\n\n"
                f"原定剩余计划：\n{remaining_str}"
            ),
        ])
        logger.info("[Replanner] action=%s | reasoning=%s", decision.action, decision.reasoning)

        if decision.action == "finish":
            last_record = state["past_steps"][-1]
            final_text = (
                last_record["result"]
                if last_record["status"] == "DEGRADED_PASS"
                else (decision.final_output or last_record["result"])
            )
            return {"plan": [], "final_response": final_text}

        if decision.action == "replace_plan":
            return {"plan": decision.new_remaining_steps}

        if not remaining_plan:
            return {"plan": [], "final_response": state["past_steps"][-1]["result"]}
        return {"plan": remaining_plan}

    # ---------------- 路由网关函数与 StateGraph 编译 ----------------
    async def route_after_verifier(state: PlanExecuteState) -> Literal["step_executor", "replanner"]:
        return "step_executor" if state["current_error_type"] == "QUALITY_DEFECT" else "replanner"

    async def route_after_replanner(state: PlanExecuteState) -> Literal["step_executor", "__end__"]:
        return END if (state.get("final_response") or not state.get("plan")) else "step_executor"

    g = StateGraph(PlanExecuteState)
    g.add_node("planner", planner_node)
    g.add_node("step_executor", step_executor_node)
    g.add_node("verifier", verifier_node)
    g.add_node("replanner", replanner_node)

    g.add_edge(START, 'planner')
    g.add_edge("planner", "step_executor")
    g.add_edge("step_executor", "verifier")
    g.add_conditional_edges("verifier", route_after_verifier, ["step_executor", "replanner"])
    g.add_conditional_edges("replanner", route_after_replanner, ["step_executor", END])

    return g.compile()
