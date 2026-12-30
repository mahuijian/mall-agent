import json
from typing import Any

from langchain_core.tools import BaseTool

from mall_agent.agent.tool_registry import shard_tools
from mall_agent.core.config import get_settings
from mall_agent.multi_agent.KnowledgeSubAgent.data_analysis_agent import build_data_analysis_agent
from mall_agent.multi_agent.KnowledgeSubAgent.knowledge_agent import build_knowledge_agent
from mall_agent.multi_agent.KnowledgeSubAgent.order_agent import build_ops_execution_agent
from mall_agent.multi_agent.evidence_store import EvidenceStore, InMemoryEvidenceStore
from mall_agent.multi_agent.supervisor_graph import build_supervisor_graph


def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"text": raw}
    return {"data": raw}

def build_mall_multi_agent(*,
                           checkpointer: Any,
                           router_llm: Any,
                           main_llm: Any,
                           sub_llm: Any,  # 子 Agent 工具少、任务窄 → 可以用更便宜的模型
                           mcp_tools: list[BaseTool],
                           local_tools: list[BaseTool],
                           evidence_store: EvidenceStore | None = None,
                           ):
    agent_settings = get_settings().agent
    all_tools = [*mcp_tools, *local_tools]
    shards = shard_tools(all_tools)
    by_name = {t.name: t for t in all_tools}
    store = evidence_store or InMemoryEvidenceStore()

    async def order_reader(order_no: str) -> dict[str, Any] | None:
        res = _as_dict(await by_name["get_order_by_order_no"].ainvoke({"order_no": order_no}))
        return res.get("order") if res.get("found") else None

    return build_supervisor_graph(
        router_llm=router_llm,
        main_llm=main_llm,
        knowledge_graph=build_knowledge_agent(sub_llm, shards["knowledge"], store),
        data_graph=build_data_analysis_agent(sub_llm, shards["data"], store),
        ops_graph=build_ops_execution_agent(
            main_llm, shards["ops"], store,  # 高危写操作用强模型
            order_reader=order_reader,
            max_refund_amount=agent_settings.max_ai_refund_amount,
        ),
        checkpointer=checkpointer,
        max_steps=agent_settings.max_steps,
    )



