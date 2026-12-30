import logging
from typing import Literal

from langchain_core.tools import BaseTool

logger = logging.getLogger(__name__)

ShardName = Literal["knowledge", "data", "order"]

TOOL_SHARDS: dict[ShardName, tuple[str, ...]] = {
    # 知识域：只读，低风险
    "knowledge": (
        "search_sop_manual",
        # "hybrid_search_kb",
        # "get_error_code_detail",
        "search_knowledge_base",
        "read_full_section",
    ),
    # 数据域：只读，但有 SQL 注入 / 越权风险 → 子图内置 SQL 护栏
    "data": (
        "get_order_by_order_no",
        "get_order_by_id",
        "list_orders",
        "get_payment_gateway_logs",
        "query_ops_metrics_sql",
    ),
    # 订单执行域：高危写操作 → 子图内置金额护栏 + HITL 审批
    "order": (
        "create_refund",
        "cancel_order",
        # "sync_payment_order_status",  # 待远端 MCP Server 注册后再启用
    ),
}

def shard_tools(all_tools: list[BaseTool]) -> dict[str, list[BaseTool]]:
    tool_names = {t.name: t for t in all_tools}

    missing = [name for names in TOOL_SHARDS.values() for name in names if name not in tool_names]
    if missing:
        raise RuntimeError(f"工具分片校验失败，以下工具未注册（MCP Server 没启动或改名了？）: {missing}")

    assigned = {name for names in TOOL_SHARDS.values() for name in names}
    orphans = sorted(set(tool_names) - assigned)
    if orphans:
        # 新增的工具没有分配给任何子 Agent：不报错，但告警，避免"加了工具却没人能用"
        logger.warning("以下工具未分配到任何分片，将不会被任何子 Agent 使用: %s", orphans)

    for shard, names in TOOL_SHARDS.items():
        if not 1 <= len(names) <= 6:
            logger.warning("分片 %s 有 %d 个工具，建议控制在 3~6 个", shard, len(names))

    return {shard: [tool_names[n] for n in names] for shard, names in TOOL_SHARDS.items()}










