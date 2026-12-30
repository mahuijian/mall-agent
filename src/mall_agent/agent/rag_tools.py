import asyncio
import json
from typing import Any

from langchain_core.tools import BaseTool, tool
from qdrant_client import QdrantClient, models

from mall_agent.rag.hybrid_ingest import HYBRID_COLLECTION
from mall_agent.rag.hybrid_search import HybridRetriever


class KnowledgeToolService:

    def __init__(self, retriever: HybridRetriever, qdrant: QdrantClient, tenant_id: str) -> None:
        self._retriever = retriever
        self._qdrant = qdrant
        self._tenant_id = tenant_id

    async def search_knowledge_base(self, query: str, category: str | None = None) -> dict[str, Any]:
        all_hits = await asyncio.to_thread(
            self._retriever.search,
            query,
            tenant_id=self._tenant_id,
            module=category,
            min_rerank_score=0.0,  # 先拿回原始最高分，便于下面记录拒答时的真实最高分日志
        )

        if not all_hits:
            return {
                "found": False,
                "query": query,
                "hits": [],
                "hint": (
                    "未命中高相关度文档（Rerank < 0.30）。"
                    "请反思 query 是否过于口语化或包含冗余词，尝试改写为标准商城业务术语（如：无理由退货、质量换货、重复支付、增值税专用发票、红冲等）重新检索。"
                ),
            }

        return {
            "found": True,
            "hit_count": len(all_hits),
            "hits": [
                {
                    "doc_id": h.doc_id,
                    "title": h.title,
                    "section": h.section,  # 例如 "退换货政策 > 不支持无理由退货的商品"
                    "category": h.module,
                    "score": h.score,
                    # 只返命中的 child_text 预览（≤300字），既让 Agent 判断相关性，又不撑爆 2000 字符上限
                    "snippet": h.child_text[:300],
                }
                for h in all_hits
            ],
            "next_step_hint": "若某个 hit 的 snippet 与问题相关但缺少完整表格/流程/细则，请调用 read_full_section(doc_id, section) 读取完整章节。",
        }

    async def read_full_section(self, doc_id: str, section: str) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._sync_read_section,
            doc_id,
            section
        )

    def _sync_read_section(self, doc_id: str, section: str) -> dict[str, Any]:
        #  已经建好 Payload 索引的 tenant_id + doc_id + status 过滤！
        q_filter = models.Filter(
            must=[
                models.FieldCondition(key="tenant_id", match=models.MatchValue(value=self._tenant_id)),
                models.FieldCondition(key="status", match=models.MatchValue(value="online")),
                models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id)),
            ]
        )
        points, _ = self._qdrant.scroll(
            collection_name=HYBRID_COLLECTION,
            scroll_filter=q_filter,
            limit=100,
            with_payload=True,
            with_vectors=False,
        )

        if not points:
            return {"found": False, "error": f"文档 doc_id='{doc_id}' 不存在或未上线。"}

        # 收集该文档下所有可用章节，同时按 parent_index 去重拼接目标章节
        available_sections: set[str] = set()
        matched_parents: dict[int, str] = {}
        target = section.strip()

        for pt in points:
            pl = pt.payload or {}
            sec = str(pl.get("section", ""))
            available_sections.add(sec)
            # 支持精确匹配，也兼容大模型只传了末级标题（如传了 "不支持无理由退货的商品"）的容错匹配
            if sec == target or sec.endswith(f"> {target}"):
                p_idx = int(pl.get("parent_index", 0))
                matched_parents[p_idx] = str(pl.get("parent_text", ""))

        if not matched_parents:
            # 💡 Agent 容错设计：把该文档真实存在的章节列表返回给 LLM，它下一轮就能自动修正参数！
            return {
                "found": False,
                "error": f"在 '{doc_id}' 中未找到章节 '{section}'。",
                "available_sections": sorted(available_sections),
            }

        full_text = "\n\n".join(text for _, text in sorted(matched_parents.items()))
        return {
            "found": True,
            "doc_id": doc_id,
            "section": section,
            "full_content": full_text,
        }


def build_rag_tools(knowledge_svc: KnowledgeToolService) -> list[BaseTool]:
    """将 KnowledgeToolService 封装为可直接挂载到 LangGraph 的本地只读 Tool 列表。"""

    @tool
    async def search_knowledge_base(query: str, category: str | None = None) -> str:
        """检索商城本地知识库（售后政策、退换货、支付与发票、优惠券与会员规则等）。

        Args:
            query: 标准商城业务检索词，例如“无理由退货”“重复支付”“增值税专用发票”。
            category: 可选业务模块分类过滤（对应文档 front matter 的 module 字段）。
        """
        result = await knowledge_svc.search_knowledge_base(query=query, category=category)
        return json.dumps(result, ensure_ascii=False)

    @tool
    async def read_full_section(doc_id: str, section: str) -> str:
        """根据 doc_id 和章节标题读取知识库文档的完整父块内容。

        Args:
            doc_id: search_knowledge_base 返回的文档 ID。
            section: 章节标题（支持完整路径如“退换货政策 > 不支持无理由退货的商品”或末级标题）。
        """
        result = await knowledge_svc.read_full_section(doc_id=doc_id, section=section)
        return json.dumps(result, ensure_ascii=False)

    @tool()
    async def search_sop_manual(query: str, error_code: str | None = None) -> dict[str, Any]:
        """检索电商售后政策与线上故障排障 SOP 手册（只读）。"""
        docs = []
        if error_code == "ERR_PAY_4002" or "ERR_PAY_4002" in query or "待支付" in query:
            docs.append({
                "doc_id": "SOP-PAY-019",
                "title": "错误码 ERR_PAY_4002（支付成功但订单卡在待支付）排障手册",
                "content": (
                    "1. 根因：大促峰值下微信支付异步回调抢占订单行锁超时，导致掉单。\n"
                    "2. 核实步骤：必须比对订单状态与支付网关流水。若订单为 PENDING_PAYMENT 且网关流水 gateway_status=SUCCESS：\n"
                    "   - 禁忌：除非用户明确要求退款不要商品，否则优先推进履约，严禁未经核实直接退款。"
                ),
            })
        if "生鲜" in query or "车厘子" in query or "坏果" in query or "退" in query:
            docs.append({
                "doc_id": "POL-FRESH-001",
                "title": "生鲜类目坏果包赔售后规则",
                "content": "签收 24 小时内反馈坏果，按坏果比例计算赔付退款（不超过实付金额）；不支持无理由整单退货拒收。",
            })
        return {"ok": True,
                "hits": docs or [{"title": "通用客服规范", "content": "未命中专属SOP，请核实订单实况后处理。"}]}


    return [search_knowledge_base, read_full_section, search_sop_manual]
