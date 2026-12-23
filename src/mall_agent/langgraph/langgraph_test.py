import json
import operator
from typing import Any, TypedDict, Annotated, Literal

from langchain_core.messages import AnyMessage, AIMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.constants import END, START
from langgraph.graph import add_messages, StateGraph
from langgraph.types import Command

MOCK_ORDER_DB: dict[str, dict[str, Any]] = {
    "ORD_1001": {
        "order_id": "ORD_1001",
        "item": "无线蓝牙鼠标",
        "pay_amount": 89.0,
        "status": "DELIVERED",
        "delivered_days": 2,
    },
    "ORD_2002": {
        "order_id": "ORD_2002",
        "item": "客制化机械键盘 Pro",
        "pay_amount": 1299.0,  # > 500 元，将触发大额退款风控拦截！
        "status": "DELIVERED",
        "delivered_days": 3,
    },
    "ORD_3003": {
        "order_id": "ORD_3003",
        "item": "Type-C 扩展坞",
        "pay_amount": 159.0,
        "status": "IN_TRANSIT",
        "delivered_days": 0,
    },
}

MOCK_LOGISTICS_DB: dict[str, str] = {
    "ORD_1001": "已签收（丰巢智能柜代收）",
    "ORD_2002": "已签收（本人签收）",
    "ORD_3003": "运输中：快件已到达【杭州转运中心】，预计明日送达",
}


@tool
def get_order_detail(order_id: str) -> str:
    """根据订单号查询电商订单详情，包括商品名称、实付金额(pay_amount)、状态与签收天数。"""
    order = MOCK_ORDER_DB.get(order_id)
    if not order:
        return json.dumps({"error": f"订单 {order_id} 不存在"}, ensure_ascii=False)
    return json.dumps(order, ensure_ascii=False)


@tool
def get_logistics_status(order_id: str) -> str:
    """根据订单号查询最新物流轨迹与派送进度。"""
    logistics = MOCK_LOGISTICS_DB.get(order_id)
    if not logistics:
        return json.dumps({"error": f"未查到订单 {order_id} 的物流信息"}, ensure_ascii=False)
    return json.dumps({"order_id": order_id, "logistics": logistics}, ensure_ascii=False)

@tool
def apply_refund(order_id: str, reason: str) -> str:
    """对指定订单执行原路退款操作。调用前建议先确认订单存在。"""
    order = MOCK_ORDER_DB.get(order_id)
    if not order:
        return json.dumps({"success": False, "msg": "订单不存在"}, ensure_ascii=False)
    order["status"] = "REFUNDED"
    return json.dumps(
        {
            "success": True,
            "order_id": order_id,
            "refund_amount": order["pay_amount"],
            "reason": reason,
            "msg": "原路退款申请已自动审核通过，预计 1-3 个工作日到账",
        },
        ensure_ascii=False,
    )


TOOLS = [get_order_detail, get_logistics_status, apply_refund]
TOOL_REGISTRY = {t.name: t for t in TOOLS}


# 图状态
class AfterSalesState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    audit_logs: Annotated[list[str], operator.add]
    loop_step: int


llm = ChatOpenAI(
    model="deepseek-flash",
    api_key="s",
    base_url="https://openaia.com/",
    temperature=0,
).bind_tools(TOOLS)

MAX_LOOP_STEPS = 5
MAX_AUTO_REFUND_AMOUNT = 500.0
MAX_REFUND_DELIVERED_DAYS = 7


async def llm_node(state: AfterSalesState) -> dict[str, Any]:
    current_step = state.get("loop_step", 0) + 1
    response: AIMessage = await llm.ainvoke(state["messages"])
    tool_names = [tc["name"] for tc in (response.tool_calls or [])]
    log_entry = (
        f"[Step {current_step}][LLM] 决定调用工具: {tool_names}"
        if tool_names
        else f"[Step {current_step}][LLM] 生成最终回复，准备结束"
    )

    # 返回增量字典（Delta）
    return {
        "messages": [response],
        "loop_step": current_step,
        "audit_logs": [log_entry],
    }


async def guard_node(state: AfterSalesState) -> Command[Literal["tool_node", "llm_node", "__end__"]]:
    if state["loop_step"] > MAX_LOOP_STEPS:
        abort_message = AIMessage(content="抱歉，当前售后查询步骤过多触发系统保护，正在为您转接人工专属客服。")

        return Command(
            update={
                "messages": [abort_message],
                "audit_logs": ["[Guard] 触发最大步数熔断，强制跳转 END"],
            },
            goto=END,
        )
    last_ai_message = state["messages"][-1]
    tool_calls = getattr(last_ai_message, "tool_calls", [])

    # 护栏规则 B：针对高危工具 apply_refund 执行金额与时效硬风控
    blocked_tool_messages: list[ToolMessage] = []
    block_logs: list[str] = []

    for tool_call in tool_calls:
        if tool_call["name"] == "apply_refund":
            order_id = tool_call["args"].get("order_id", "")
            order = MOCK_ORDER_DB.get(order_id)
            if not order and order.get("pay_amount", 0) > MAX_AUTO_REFUND_AMOUNT:
                reason_text = (
                    f"【风控系统物理拦截】订单 {order_id} 实付金额为 ¥{order['pay_amount']}，"
                    f"超过自动退款上限 ¥{MAX_AUTO_REFUND_AMOUNT}。禁止自动退款，请告知用户需提交人工主管审批。"
                )
                # 注意：必须为被拦截的 tool_call 补齐对应的 ToolMessage（携带原 tool_call_id），
                # 否则直接跳回 llm_node 时，大模型 API 会因 AIMessage.tool_calls 缺少配对的 ToolMessage 而报 400 错误！
                blocked_tool_messages.append(
                    ToolMessage(content=reason_text, tool_call_id=tool_call["id"], name=tool_call["name"])
                )
                block_logs.append(f"[Guard] 拦截大额退款: order={order_id}, amount={order['pay_amount']}")

            elif order and order["delivered_days"] > MAX_REFUND_DELIVERED_DAYS:
                reason_text = (
                    f"【风控系统物理拦截】订单 {order_id} 已签收 {order['delivered_days']} 天，"
                    f"超出 7 天无理由退货期限，禁止自动退款。"
                )
                blocked_tool_messages.append(
                    ToolMessage(content=reason_text, tool_call_id=tool_call["id"], name=tool_call["name"])
                )
                block_logs.append(f"[Guard] 拦截超期退款: order={order_id}")

    # 如果存在任何被拦截的调用：若同一轮还有其他未拦截的 tool_call，也一并补齐跳过提示，确保每个 tool_call_id 都有闭合响应
    if blocked_tool_messages:
        blocked_ids = {m.tool_call_id for m in blocked_tool_messages}
        for tc in tool_calls:
            if tc["id"] not in blocked_ids:
                blocked_tool_messages.append(
                    ToolMessage(
                        content="因同批次高危操作触发风控拦截，本工具调用已取消。",
                        tool_call_id=tc["id"],
                        name=tc["name"],
                    )
                )

        return Command(
            update={
                "messages": blocked_tool_messages,
                "audit_logs": block_logs,
            },
            goto="llm_node",
        )

    # 所有校验通过，放行至 tool_node
    return Command(
        update={"audit_logs": ["[Guard] 业务护栏校验通过，放行至 tool_node"]},
        goto="tool_node",
    )


async def tool_node(state: AfterSalesState) -> dict[str, Any]:
    """
    节点 3：手工编写的工具执行节点（彻底看清内置 ToolNode 背后到底做了什么）。
    遍历最后一条 AIMessage 的 tool_calls，执行对应函数并组装 ToolMessage 增量返回。
    """
    last_ai_msg = state["messages"][-1]
    tool_messages: list[ToolMessage] = []
    exec_logs: list[str] = []

    for tc in getattr(last_ai_msg, "tool_calls", []):
        tool_name = tc["name"]
        tool_args = tc["args"]
        tool_call_id = tc["id"]

        target_tool = TOOL_REGISTRY.get(tool_name)
        if not target_tool:
            obs = json.dumps({"error": f"未知工具: {tool_name}"}, ensure_ascii=False)
        else:
            try:
                obs = await target_tool.ainvoke(tool_args)
            except Exception as e:
                obs = json.dumps({"error": f"工具执行异常: {str(e)}"}, ensure_ascii=False)

        # 核心契约：ToolMessage 必须绑定对应的 tool_call_id
        tool_messages.append(
            ToolMessage(content=str(obs), tool_call_id=tool_call_id, name=tool_name)
        )
        exec_logs.append(f"[Tool] 执行 {tool_name}({tool_args}) -> {obs}")

    return {
        "messages": tool_messages,
        "audit_logs": exec_logs,
    }


# =====================================================================
# 4. 定义条件路由函数 & 组装编译 StateGraph
# =====================================================================
def route_after_llm(state: AfterSalesState) -> Literal["guard_node", "__end__"]:
    """经典条件边路由函数：只读 State 判断分流，不修改 State。"""
    last_msg = state["messages"][-1]
    if getattr(last_msg, "tool_calls", None):
        return "guard_node"
    return END


def build_after_sales_graph():
    # 1. 传入状态 Schema 创建图构建器
    builder = StateGraph(AfterSalesState)

    # 2. 注册三个节点
    builder.add_node("llm_node", llm_node)
    builder.add_node("guard_node", guard_node)
    builder.add_node("tool_node", tool_node)

    # 3. 连接边（普通边 + 经典条件边 + guard_node 内部的 Command 动态边）
    builder.add_edge(START, "llm_node")
    builder.add_conditional_edges(
        "llm_node",
        route_after_llm,
        {
            "guard_node": "guard_node",
            END: END,
        },
    )
    # 注意：guard_node 不需要调 add_edge / add_conditional_edges！
    # 因为它的返回类型注解 Command[Literal["tool_node", "llm_node", "__end__"]] 已经声明了路由目标。
    builder.add_edge("tool_node", "llm_node")

    # 4. 编译成可执行状态机
    return builder.compile()

# if __name__ == '__main__':
#     graph = build_after_sales_graph()
#
#     # 产出 1：导出 Mermaid 状态流转图源码（无需请求大模型即可静态导出！）
#     print("【导出的 Mermaid 状态机拓扑图】")
#     print(graph.get_graph().draw_mermaid_png())

