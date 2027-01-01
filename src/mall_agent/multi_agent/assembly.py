import json
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool
from langgraph.store.base import BaseStore

from mall_agent.agent.tool_registry import shard_tools
from mall_agent.core.config import get_settings
from mall_agent.memory.long_term.store_factory import create_in_memory_store
from mall_agent.multi_agent.KnowledgeSubAgent.data_analysis_agent import build_data_analysis_agent
from mall_agent.multi_agent.KnowledgeSubAgent.knowledge_agent import build_knowledge_agent
from mall_agent.multi_agent.KnowledgeSubAgent.order_agent import build_order_agent
from mall_agent.multi_agent.evidence_store import EvidenceStore, InMemoryEvidenceStore
from mall_agent.multi_agent.supervisor_graph import build_supervisor_graph
from mall_agent.skills.dynamic_tool_router import DynamicToolRouter
from mall_agent.skills.skill_registry import SkillRegistry

_DEFAULT_SKILLS_DIR = Path(__file__).resolve().parents[3] / "skills"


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
                           memory_store: BaseStore | None = None,
                           skills_dir: Path = _DEFAULT_SKILLS_DIR,
                           embed_model: Any | None = None,  # 传入 main.py 里已加载的 bge-m3 SentenceTransformer!
                           ):
    agent_settings = get_settings().agent
    all_tools = [*mcp_tools, *local_tools]

    # 🟠 核心组装：初始化 L1/L2 技能注册表 + L3 百级工具动态路由器
    skill_registry = SkillRegistry(skills_dir)
    tool_router = DynamicToolRouter(all_tools, skill_registry, embed_model=embed_model)

    # shards = shard_tools(all_tools)
    # by_name = {t.name: t for t in all_tools}
    store = evidence_store or InMemoryEvidenceStore()

    async def order_reader(order_no: str) -> dict[str, Any] | None:
        # res = _as_dict(await by_name["get_order_by_order_no"].ainvoke({"order_no": order_no}))

        getter = tool_router.get_tool("get_order_by_order_no")
        if getter is None:
            return None
        res = _as_dict(await getter.ainvoke({"order_no": order_no}))

        return res.get("order") if res.get("found") else None

    return build_supervisor_graph(
        router_llm=router_llm,
        main_llm=main_llm,
        knowledge_graph=build_knowledge_agent(
            sub_llm,
            store,
            skill_registry=skill_registry,
            tool_router=tool_router,
        ),
        data_graph=build_data_analysis_agent(sub_llm, store,
                                             skill_registry=skill_registry,
                                             tool_router=tool_router, ),
        order_graph=build_order_agent(
            main_llm, store,  # 高危写操作用强模型
            order_reader=order_reader,
            max_refund_amount=agent_settings.max_ai_refund_amount,
            skill_registry=skill_registry,
            tool_router=tool_router,
        ),
        checkpointer=checkpointer,
        max_steps=agent_settings.max_steps,
        store=memory_store,
    )
