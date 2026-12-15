"""依赖注入装配。

作用域约定：
- TokenCounter、LLMClient：进程内单例（lru_cache），创建成本高，线程和协程安全。
- DB Session、Repository、Service：每个请求一个，请求结束即释放。
"""
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from mall_agent.core.config import get_settings
from mall_agent.infrastructure.db.session import get_db_session
from mall_agent.infrastructure.llm.client import LLMClient
from mall_agent.memory.context_trimmer import ContextTrimmer
from mall_agent.memory.token_counter import TokenCounter
from mall_agent.repositories.chat_repository import ChatRepository
from mall_agent.repositories.order_repository import OrderRepository
from mall_agent.services.chat_service import ChatService
from mall_agent.agent.tools import ToolExecutor


@lru_cache
def get_token_counter() -> TokenCounter:
    return TokenCounter(get_settings().llm.tokenizer_model)


@lru_cache
def get_llm_client() -> LLMClient:
    return LLMClient()


async def get_current_user_id(
    x_user_id: Annotated[int, Header(alias="X-User-Id", gt=0, description="网关鉴权后透传的用户 ID")],
) -> int:
    """当前版本信任网关透传的用户 ID。
    生产环境应替换为 JWT 解析（如 get_current_user），从 token 中取 sub，不能信任客户端自报。"""
    return x_user_id


def get_chat_service(
    db: Annotated[AsyncSession, Depends(get_db_session)],
    counter: Annotated[TokenCounter, Depends(get_token_counter)],
    llm: Annotated[LLMClient, Depends(get_llm_client)],
) -> ChatService:
    repo = ChatRepository(db, counter)
    trimmer = ContextTrimmer(counter, llm, repo)
    tools = ToolExecutor(OrderRepository(db), get_settings().context.tool_output_max_chars)
    return ChatService(db, repo, trimmer, llm, tools, counter)