import asyncio
import json
import logging
from typing import Any

from openai import AsyncOpenAI

from mall_agent.core.config import get_settings
from mall_agent.infrastructure.llm.client import LLMClient

logger = logging.getLogger(__name__)

REWRITE_SYSTEM_PROMPT = """你是电商知识库检索词改写器。请结合对话历史，将用户的最新提问改写为独立、完整的检索词。
要求：
1. 将"它"、"这个"、"那"等代词或省略的主语，替换为历史中具体的商品名、型号、类名或业务规则。
2. 严禁修改或丢弃专有词（如错误码 ERR_4002、类名 httpx.AsyncClient、型号 W3 Pro、版本号 v2.3.1）。
3. 若最新提问已是独立完整问题或切换了新话题，原样输出最新提问，不要强行拼接历史。
4. 只输出改写后的检索词（50字以内），严禁回答问题或添加任何解释。"""


class QueryRewriter:
    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm
        self._cfg = get_settings()

    async def rewrite_query(self,
                            raw_query: str,
                            history: list[dict[str, Any]],
                            timeout_sec: float = 1.5):
        llm_config = self._cfg.llm
        clean_query = raw_query.strip()
        if not history:
            return clean_query
            # 2. 只取最近 6 条（约 3 轮）user/assistant 纯文本，剔除冗长的 tool JSON 降低延迟
        lines = [
            f"{'用户' if m['role'] == 'user' else '客服'}：{m['content'][:200]}"
            for m in history[-6:]
            if m.get("role") in ("user", "assistant") and m.get("content")
        ]

        if not lines:
            return clean_query
        prompt = "【对话历史】\n" + "\n".join(lines) + f"\n\n【最新提问】\n{clean_query}"

        try:

            rewritten = await asyncio.wait_for(self._llm.chat_query_rewrite(model=llm_config.chat_model,
                                                                            messages=build_request_messages(prompt),
                                                                            temperature=0.0), timeout_sec)
            logger.info(f"改写query rewritten query llm response: {rewritten}")
            return rewritten or clean_query

        except Exception as e:
            logger.error("Query rewrite degraded (raw=%r): %s", clean_query, e)
            return clean_query


def build_request_messages(user_text: str) -> list[dict[str, Any]]:
    """组装请求消息。顺序即缓存策略：稳定内容在前，易变内容在后。"""
    messages: list[dict[str, Any]] = [{"role": "system", "content": REWRITE_SYSTEM_PROMPT},
                                      {"role": "user", "content": user_text}]

    logger.info(f"改写query rewritten query llm request message {json.dumps(messages, ensure_ascii=False)}")
    return messages
