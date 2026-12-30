import json
import logging
from typing import Any, Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import ToolException, tool, InjectedToolCallId
from pydantic import Field

log = logging.getLogger(__name__)

# ---------------- 模拟的订单中心 / 退款账本（生产替换为 Repository） ----------------
ORDERS: dict[str, dict[str, Any]] = {
    "ORD-1001": {
        "user_id": "u_1001", "item": "智利 JJ 级车厘子 2.5kg", "paid": 198.0,
        "refunded": 0.0, "status": "SIGNED", "logistics": "顺丰冷链 SF1234567，6 小时前已签收",
    },
    "ORD-1002": {
        "user_id": "u_1001", "item": "iPhone 17 Pro 256G", "paid": 8999.0,
        "refunded": 0.0, "status": "SHIPPED", "logistics": "京东物流 JD998877，运输中（上海转运中心）",
    },
}

REFUND_LEDGER: dict[str, dict[str, Any]] = {}

NOTIFY_LOG: list[dict[str, Any]] = []


def _current_user(config: RunnableConfig) -> str:
    user_id = (config.get("configurable") or {}).get("user_id")

    if not user_id:
        raise ToolException("登陆上下文缺少用户id")

    return user_id


def _owner_order(order_id: str, config: RunnableConfig) -> dict[str, Any]:
    user_id = (config.get("configurable") or {}).get("user_id")

    order = ORDERS.get(order_id)
    if order is None or order["user_id"] != user_id:
        raise ToolException("用户订单不存在")
    return order


@tool
async def query_order(
        order_id: Annotated[str, Field(description="订单号，例如 ORD-1001")],
        config: RunnableConfig,
) -> str:
    """查询订单详情：商品、实付金额、已退金额、订单状态。只读操作。"""
    order = _owner_order(order_id, config)

    return json.dumps(order, ensure_ascii=False)


@tool
async def query_logistics(
        order_id: Annotated[str, Field(description="订单号")],
        config: RunnableConfig,
) -> str:
    """查询订单物流轨迹。只读操作。"""
    o = _owner_order(order_id, config)
    return json.dumps({"order_id": order_id, "logistics": o["logistics"]}, ensure_ascii=False)


@tool
async def search_refund_policy(
        category: Annotated[str, Field(description="商品类目，例如 生鲜、数码")],
) -> str:
    """检索售后政策。只读操作。"""
    policies = {
        "生鲜": "签收 24 小时内坏果可申请赔付，坏果比例 ≤50% 按比例退款，需提供照片凭证。",
        "数码": "签收 7 天内无理由退货，激活后不支持无理由退货。",
    }
    return policies.get(category, "未找到该类目政策，请转人工。")


@tool
async def create_refund(order_id: Annotated[str, Field(description="订单号")],
                        amount: Annotated[float, Field(gt=0, description="退款金额（元）")],
                        reason: Annotated[str, Field(min_length=2, max_length=200, description="退款原因")],
                        tool_call_id: Annotated[str, InjectedToolCallId],
                        config: RunnableConfig):
    """发起退款（资金操作，高危）。"""
    logging.info("发起退款")
    if tool_call_id in REFUND_LEDGER:
        return json.dumps({"idempotent_hit": True, **REFUND_LEDGER[tool_call_id]}, ensure_ascii=False)
    order = _owner_order(order_id, config)
    refundable = round(order["paid"] - order["refunded"], 2)

    if refundable < amount:
        raise ToolException("退款金额大雨订单金额")

    order["refunded"] = round(order["refunded"] + amount, 2)

    record = {"refund_no": f"RF-{tool_call_id[-8:]}", "order_id": order_id, "amount": amount, "reason": reason}
    REFUND_LEDGER[tool_call_id] = record
    return json.dumps({"success": True, **record}, ensure_ascii=False)


@tool
async def cancel_order(
        order_id: Annotated[str, Field(description="订单号")],
        reason: Annotated[str, Field(min_length=2, max_length=200, description="取消原因")],
        config: RunnableConfig,
) -> str:
    """取消订单并拦截物流（履约变更，高危）。"""
    logging.info("取消订单")
    o = _owner_order(order_id, config)
    if o["status"] == "SIGNED":
        raise ToolException("订单已签收，不能取消，请走退款流程")
    o["status"] = "CANCELLED"
    return json.dumps({"success": True, "order_id": order_id, "status": "CANCELLED"}, ensure_ascii=False)


@tool
async def notify_customer(
        order_id: Annotated[str, Field(description="订单号")],
        content: Annotated[str, Field(min_length=2, max_length=300, description="短信内容")],
        config: RunnableConfig,
) -> str:
    """给用户发送短信通知（对外触达，高危）。"""
    logging.info("给用户发送短信通知")
    _owner_order(order_id, config)
    NOTIFY_LOG.append({"order_id": order_id, "content": content})
    return json.dumps({"success": True, "channel": "sms"}, ensure_ascii=False)


READ_ONLY_TOOLS = [query_logistics, query_order, search_refund_policy]

# 只读工具白名单（Default-Deny 零信任原则：不在白名单内的 MCP 工具全部视为高危写操作！）
READ_ONLY_TOOL_WHITELIST: frozenset[str] = frozenset({
    "search_sop_manual",
    "search_knowledge_base",
    "read_full_section",
    "get_order_by_order_no",
    "get_payment_gateway_logs",
    "query_ops_metrics_sql",
    "list_orders"
})

HIGH_RISK_TOOLS = [create_refund, cancel_order, notify_customer]
ALL_TOOLS = READ_ONLY_TOOLS + HIGH_RISK_TOOLS
READ_ONLY_NAMES = frozenset(t.name for t in READ_ONLY_TOOLS)
READ_ONLY_TOOL_NAMES = frozenset(t for t in READ_ONLY_TOOL_WHITELIST)
TOOLS_BY_NAME = {t.name: t for t in ALL_TOOLS}

# 给审批人看的风险说明
RISK_META: dict[str, dict[str, str]] = {
    "create_refund": {"level": "P0", "category": "资金", "hint": "核对金额 ≤ 可退金额、是否有凭证"},
    "cancel_order": {"level": "P1", "category": "履约", "hint": "确认未发货或可拦截"},
    "notify_customer": {"level": "P1", "category": "对外触达短信", "hint": "检查话术合规、无敏感承诺"},
}


def is_high_risk(tool_name: str) -> bool:
    """默认拒绝（白名单）：只有明确登记为只读的工具才放行。"""
    return tool_name not in READ_ONLY_NAMES


def is_high_risk_tool(tool_name: str) -> bool:
    """默认拒绝（白名单）：只有明确登记为只读的工具才放行。"""
    return tool_name not in READ_ONLY_TOOL_NAMES
