import json
from collections.abc import Callable, Awaitable
from typing import Any

from mall_agent.repositories.order_repository import OrderRepository

_RAW_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "query_order_status",
            "description": "根据订单号查询订单状态与金额，只能查询当前用户自己的订单",
            "parameters": {
                "type": "object",
                "properties": {"order_no": {"type": "string", "description": "订单号，例如 NO202612010001"}},
                "required": ["order_no"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_logistics",
            "description": "根据订单号查询物流公司与运单号，只能查询当前用户自己的订单",
            "parameters": {
                "type": "object",
                "properties": {"order_no": {"type": "string", "description": "订单号"}},
                "required": ["order_no"],
                "additionalProperties": False,
            },
        },
    },
]

TOOL_SCHEMAS: list[dict[str, Any]] = sorted(_RAW_TOOL_SCHEMAS, key=lambda t: t["function"]["name"])

_NOT_FOUND = {"found": False, "message": "未找到该订单，或订单不属于当前用户"}


class ToolExecutor:

    def __init__(self, orders: OrderRepository, max_output_chars: int):
        self._orders = orders
        self._max_chars = max_output_chars
        self._handlers: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
            "query_order_status": self._query_order_status,
            "query_logistics": self._query_logistics,
        }

    async def execute(self, user_id: int, name: str, arguments: str) -> str:
        """执行工具并返回字符串。tool 消息的 content 必须是字符串。"""
        handler = self._handlers.get(name)
        if handler is None:
            result: dict[str, Any] = {"error": f"未知工具: {name}"}
        else:
            try:
                args = json.loads(arguments or "{}")  # 模型生成的参数是 JSON 字符串
                result = await handler(user_id, **args)
            except (json.JSONDecodeError, TypeError) as exc:
                result = {"error": f"参数错误: {exc}"}

        text = json.dumps(result, ensure_ascii=False, default=str)
        if len(text) > self._max_chars:
            # 截断后仍保持合法 JSON，并标记 truncated，模型能知道结果不完整
            text = json.dumps({"truncated": True, "preview": text[: self._max_chars]},
                              ensure_ascii=False)
        return text

    async def _query_order_status(self, user_id: int, order_no: str) -> dict[str, Any]:
        order = await self._orders.find_by_user_and_order_no(user_id, order_no)
        if not order:
            return {}
        return {
            "found": True,
            "order_no": order.order_no,
            "order_status": order.status,
            "total_amount": str(order.total_amount),
            "created_at": order.created_at.isoformat(),
        }

    async def _query_logistics(self, user_id: int, order_no: str) -> dict[str, Any]:
        order = await self._orders.find_by_user_and_order_no(user_id, order_no)
        if order is None:
            return dict(_NOT_FOUND)
        return {
            "found": True,
            "order_no": order.order_no,
            "logistics_company": order.logistics_company,
            "tracking_no": order.tracking_no,
        }
