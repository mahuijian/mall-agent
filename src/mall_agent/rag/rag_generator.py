import asyncio
import html
import json
import logging
import re
from dataclasses import asdict
from typing import Any

from openai import AsyncOpenAI, APIError

from mall_agent.core.config import get_settings
from mall_agent.rag.hybrid_search import DEFAULT_MIN_DEGRADED_SCORE, HybridRetriever, SearchHit
from mall_agent.rag.query_rewriter import QueryRewriter
from mall_agent.schemas.rag import Citation

logger = logging.getLogger(__name__)
HARD_ABSTAIN_REPLY = "抱歉，现有商城知识库暂未覆盖该问题，建议您联系人工客服进一步核实。"
DEGRADED_MIN_RRF_SCORE = DEFAULT_MIN_DEGRADED_SCORE

# 静态常量 System Prompt（不含动态时间与检索内容，确保命中大模型服务端 Prefix Cache）
GROUNDING_SYSTEM_PROMPT = """你是「商城智能体」官方知识库助手。请严格且仅依据用户消息 <context> 标签内的资料作答。
要求：
1. 严禁脑补：只能使用 <context> 中明确记载的事实、数字与规则，严禁动用预训练记忆推测或承诺。
2. 缺失拒答：若 <context> 无法回答问题，直接回复"抱歉，现有商城知识库暂未覆盖该问题，建议联系人工客服"（此时不标引用号）；若仅覆盖部分问题，仅回答有据部分，未提及部分明确说明"现有知识库暂未提及"。
3. 引用溯源：所有引自资料的关键结论句末必须标注编号，格式严格为 [1] 或 [1][2]，严禁编造不存在的编号。"""

# 匹配模型输出的引用编号，如 [1]、[2]
_CITATION_RE = re.compile(r"\[(\d+)\]")

class RagGenerator:

    def __init__(
            self,
            retriever: HybridRetriever,
            openai_client: AsyncOpenAI,
            *,
            rewrite_model: str | None = None,
            answer_model: str | None = None,
            min_rerank_score: float = 0.30,
            query_rewriter: QueryRewriter,
    ) -> None:
        llm_cfg = get_settings().llm
        self._retriever = retriever
        self._client = openai_client
        # 改写默认复用配置中的轻量模型（summary_model），生成使用主模型（chat_model）
        self._rewrite_model = rewrite_model or llm_cfg.summary_model
        self._answer_model = answer_model or llm_cfg.chat_model
        self._min_score = min_rerank_score
        self._query_rewriter = query_rewriter

    async def stream_answer(self,
                            tenant_id: str,
                            raw_query: str,
                            history: list[dict[str, Any]] | None = None,
                            module: str | None = None, ):
        history = history or []

        # Step 1: 多轮 Query 改写（指代消解）
        standalone_query = await (self._query_rewriter.
                                  rewrite_query(raw_query=raw_query, history=history, timeout_sec=3))
        yield _sse("rewrite", {"raw_query": raw_query, "standalone_query": standalone_query})

        # Step 2: 调用 Day 2 混合检索 + Rerank
        # 生产关键：retriever.search 内含同步模型推理，必须用 to_thread 扔到线程池，避免阻塞异步事件循环！
        all_hits = await asyncio.to_thread(
            self._retriever.search,
            standalone_query,
            tenant_id=tenant_id,
            module=module,
            min_rerank_score=0.0,  # 先拿回原始最高分，便于下面记录拒答时的真实最高分日志
        )

        # Step 3: 低分硬拒答门控（低于阈值直接短路返回，不调大模型，0 幻觉 0 Token 浪费）
        if _is_low_score(all_hits, self._min_score):
            top1_score = all_hits[0].score if all_hits else 0.0
            logger.info("RAG hard abstained: query=%r top1_score=%.4f", standalone_query, top1_score)
            yield _sse("citations", {"abstained": True, "top1_score": top1_score, "items": []})
            yield _sse("delta", {"content": HARD_ABSTAIN_REPLY})
            yield _sse("done", {"hard_abstained": True, "valid_citations": []})
            return

        # 剔除排在后面的低分凑数块，只把达标的父块喂给 LLM
        if all_hits[0].degraded:
            valid_hits = [h for h in all_hits if h.score >= DEGRADED_MIN_RRF_SCORE]
        else:
            valid_hits = [h for h in all_hits if h.score >= self._min_score]

        # Step 4: 组装编号 <context>，并先把 citations 溯源字典推给前端准备渲染角标
        context_xml, citations = _build_context(valid_hits)
        yield _sse("citations", {"abstained": False, "items": [asdict(c) for c in citations]})
        # 动态 <context> 只放在最后一轮 user 消息里（切勿拼进 System Prompt 破坏前缀缓存，也不要落库进历史表！）
        user_message = f"{context_xml}\n\n【用户问题】\n{html.escape(standalone_query, quote=False)}"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": GROUNDING_SYSTEM_PROMPT},
            *[m for m in history[-4:] if m.get("role") in ("user", "assistant") and m.get("content")],
            {"role": "user", "content": user_message},
        ]

        # Step 5: 流式调用大模型（低温 0.1 抑制发散）
        try:
            stream = await self._client.chat.completions.create(
                model=self._answer_model, messages=messages, temperature=0.1, stream=True,
            )
        except APIError as exc:
            logger.exception("LLM stream failed")
            yield _sse("error", {"message": "智能客服繁忙，请稍后重试"})
            await asyncio.sleep(0.5)
            return

        answer_parts: list[str] = []
        try:
            async for chunk in stream:
                delta = chunk.choices[0].delta.content if chunk.choices else None
                if delta:
                    answer_parts.append(delta)
                    yield _sse("delta", {"content": delta})
                    await asyncio.sleep(0.05)
        finally:
            # 生产关键：一旦前端用户关掉网页中断流，立即关闭上游连接停止大模型继续推理计费！
            await stream.close()

        # Step 6: 提取并校验引用编号，记录越界伪造告警（例如只给了 2 篇文档却标了 [3]）
        full_answer = "".join(answer_parts)
        cited_nums = {int(n) for n in _CITATION_RE.findall(full_answer)}
        valid_nums = sorted(n for n in cited_nums if 1 <= n <= len(citations))
        phantom_nums = sorted(n for n in cited_nums if n < 1 or n > len(citations))
        if phantom_nums:
            logger.warning("Phantom citations %s in query=%r", phantom_nums, standalone_query)

        yield _sse("done", {
            "hard_abstained": False,
            "valid_citations": valid_nums,
            "phantom_citations": phantom_nums,
        })




def _sse(event: str, data: dict[str, Any]) -> str:
    """封装标准 SSE 事件帧（末尾必须双换行）。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _is_low_score(hits: list[SearchHit], min_rerank_score: float) -> bool:
    """硬拒答判定：Reranker 正常时用 Rerank 阈值；降级时用 RRF 阈值，防止单路召回的无关内容以 0.5 分通过。"""
    if not hits:
        return True
    top1 = hits[0]
    return (top1.score < DEGRADED_MIN_RRF_SCORE) if top1.degraded else (top1.score < min_rerank_score)


def _build_context(hits: list[SearchHit]) -> tuple[str, list[Citation]]:
    """将检索命中的父块格式化为编号 [1][2] 的 <context> XML，并转义尖括号防止提示词标签注入。"""
    docs_xml: list[str] = []
    citations: list[Citation] = []
    for idx, h in enumerate(hits, start=1):
        safe_body = html.escape(h.parent_text.strip(), quote=False)
        docs_xml.append(f'<doc id="[{idx}]" title="{h.title}" section="{h.section}">\n{safe_body}\n</doc>')
        citations.append(Citation(
            ref_id=idx, doc_id=h.doc_id, title=h.title,
            section=h.section, score=h.score, snippet=h.child_text, parent_text=h.parent_text,
        ))
    return "<context>\n" + "\n\n".join(docs_xml) + "\n</context>", citations
