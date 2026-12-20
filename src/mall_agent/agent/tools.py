import json
from collections.abc import Callable, Awaitable
from typing import Any

from mall_agent.agent.rag_tools import KnowledgeToolService
from mall_agent.agent.sql_tools import MetricsSqlToolService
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
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "description": (
                "检索商城官方知识库（含退换货政策、退款规则、支付与发票说明、订单配送、优惠券与会员、购物指南及错误码FAQ）。"
                "采用混合检索 + Rerank，仅返回匹配章节的短摘要（snippet）以及 doc_id、section。"
                "注意：1. 用户打招呼、闲聊、寒暄时严禁调用！2. 若 found=false 或摘要不相关，请换用更标准的业务关键词重试。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "精炼的检索关键词（避免整句口语），例如 '增值税专用发票 换开 红冲' 或 '质量问题 换货 运费'",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["payment", "order", "after_sale", "promotion", "product", "general"],
                        "description": "可选业务模块过滤；不确定所属模块时不传，避免漏召回",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_full_section",
            "description": (
                "根据 search_knowledge_base 返回的 doc_id 和 section 面包屑，读取该章节的完整原文（包含完整 Markdown 表格、条件清单与操作步骤）。"
                "当摘要 snippet 无法覆盖所有细节时，必须调用此工具精读全文，严禁凭摘要猜测！"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "doc_id": {"type": "string", "description": "文档 ID，例如 'returns-and-exchanges.md'"},
                    "section": {
                        "type": "string",
                        "description": "完整章节面包屑，必须复制 search_knowledge_base 返回的 section，如 '退换货政策 > 不支持无理由退货的商品'",
                    },
                },
                "required": ["doc_id", "section"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_metrics_db",
            "description": (
                "执行只读 PostgreSQL SQL 查询，专用于回答系统接口报错统计、TopN 排名、大模型 Token 消耗与延迟汇总等结构化聚合问题。\n"
                "【可查询的表结构】:\n"
                "1. t_api_error_log (网关接口报错日统计表):\n"
                "   - stat_date (DATE): 统计日期\n"
                "   - api_path (VARCHAR): 接口路径，如 '/api/v1/pay/callback'\n"
                "   - service_name (VARCHAR): 所属微服务\n"
                "   - error_code (VARCHAR): 业务错误码，如 'ERR_4002'\n"
                "   - error_count (INTEGER): 当日报错次数（重要：统计总报错次数必须用 SUM(error_count)，不能用 COUNT(*)！）\n"
                "2. t_llm_call_log (大模型调用监控表):\n"
                "   - model (VARCHAR), purpose (VARCHAR: 'chat'/'summary'), prompt_tokens (INT), cached_tokens (INT), "
                "completion_tokens (INT), latency_ms (INT), created_at (TIMESTAMPTZ)\n"
                "【PostgreSQL 语法提示】:\n"
                "- 上个月时间范围: stat_date >= date_trunc('month', CURRENT_DATE - INTERVAL '1 month')::date "
                "AND stat_date < date_trunc('month', CURRENT_DATE)::date\n"
                "- 仅支持单条 SELECT，自动强制 LIMIT <= 50。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "合法的 PostgreSQL 单条只读 SELECT 语句"},
                },
                "required": ["sql"],
                "additionalProperties": False,
            },
        },
    },
]

TOOL_SCHEMAS: list[dict[str, Any]] = sorted(_RAW_TOOL_SCHEMAS, key=lambda t: t["function"]["name"])

_NOT_FOUND = {"found": False, "message": "未找到该订单，或订单不属于当前用户"}


class ToolExecutor:

    def __init__(self, orders: OrderRepository, max_output_chars: int,
                 knowledge: KnowledgeToolService,
                 metricsSqlToolService:MetricsSqlToolService):
        self._orders = orders
        self._max_chars = max_output_chars
        self._knowledge = knowledge
        self._metrics_sql = metricsSqlToolService
        self._handlers: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
            "query_order_status": self._query_order_status,
            "query_logistics": self._query_logistics,
            "search_knowledge_base": lambda _uid, **kw: self._knowledge.search_knowledge_base(**kw),
            "read_full_section": lambda _uid, **kw: self._knowledge.read_full_section(**kw),
            "query_metrics_db": lambda _uid, **kw: self._metrics_sql.query_metrics_db(**kw),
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
            return {
                "found": False,
                "order_no": order_no,
                "user_id": user_id,
                "message": "未找到该订单，或订单不属于当前用户",
            }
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
