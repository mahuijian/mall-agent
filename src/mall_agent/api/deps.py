"""依赖注入装配。

作用域约定：
- TokenCounter、LLMClient：进程内单例（lru_cache），创建成本高，线程和协程安全。
- DB Session、Repository、Service：每个请求一个，请求结束即释放。
"""
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mall_agent.agent.rag_tools import KnowledgeToolService
from mall_agent.agent.sql_tools import MetricsSqlToolService
from mall_agent.agent.tools import ToolExecutor
from mall_agent.core.auth import decode_access_token
from mall_agent.core.config import get_settings
from mall_agent.core.exceptions import AppError, ErrorCode
from mall_agent.infrastructure.db.session import SessionFactory, get_db_session
from mall_agent.infrastructure.llm.client import LLMClient
from mall_agent.memory.context_trimmer import ContextTrimmer
from mall_agent.memory.token_counter import TokenCounter
from mall_agent.repositories.chat_repository import ChatRepository
from mall_agent.repositories.mcp_repository import McpRepository
from mall_agent.repositories.order_repository import OrderRepository
from mall_agent.schemas.user import CurrentUser, UserRole
from mall_agent.services.chat_service import ChatService
from mall_agent.services.mall_graph_service import MallGraphService
from mall_agent.services.mcp_service import McpService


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


async def get_current_user(
        authorization: Annotated[str | None, Header(alias="Authorization",
                                                    description="Bearer JWT Token")] = None,
        x_user_id: Annotated[str | None, Header(alias="X-User-Id", min_length=1, max_length=64,
                                                description="网关鉴权后透传的用户 ID（兼容模式）")] = None,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id", min_length=1, max_length=64,
                                                  description="网关鉴权后透传的租户 ID")] = None,
        x_user_role: Annotated[UserRole, Header(alias="X-User-Role",
                                                description="网关鉴权后透传的角色")] = "customer",
) -> CurrentUser:
    """统一身份来源依赖：优先解析 Authorization: Bearer <token> 中的 JWT claims。

    - 只要请求带了 Authorization 请求头，就必须严格验签，失败直接返回 401。
    - 未带 Authorization 时，兼容读取 X-User-Id / X-Tenant-Id / X-User-Role（便于本地调试）。
    """
    if authorization is not None and authorization.strip():
        scheme, _, raw_token = authorization.strip().partition(" ")
        if scheme.lower() != "bearer" or not raw_token.strip():
            raise AppError(ErrorCode.UNAUTHORIZED, "Authorization 格式必须为 Bearer <token>", http_status=401)
        return decode_access_token(raw_token.strip())

    if x_user_id is None or not x_user_id.strip():
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "缺少身份凭证：请传入 Authorization: Bearer <token>",
            http_status=401,
        )

    tenant_id = x_tenant_id or get_settings().rag.tenant
    return CurrentUser(user_id=x_user_id.strip(), tenant_id=tenant_id.strip(), role=x_user_role)


def get_chat_service(
        request: Request,  # FastAPI 自动注入当前请求对象，用于读取 app.state 单例
        db: Annotated[AsyncSession, Depends(get_db_session)],
        counter: Annotated[TokenCounter, Depends(get_token_counter)],
        llm: Annotated[LLMClient, Depends(get_llm_client)],
) -> ChatService:
    settings = get_settings()
    knowledge_svc = KnowledgeToolService(
        retriever=request.app.state.retriever,
        qdrant=request.app.state.qdrant,
        tenant_id=settings.rag.tenant,
    )
    metrics_sql_svc = MetricsSqlToolService(SessionFactory)
    repo = ChatRepository(db, counter)
    trimmer = ContextTrimmer(counter, llm, repo)
    tools = ToolExecutor(OrderRepository(db), get_settings().context.tool_output_max_chars,
                         knowledge=knowledge_svc,
                         metricsSqlToolService=metrics_sql_svc,)
    return ChatService(db, repo, trimmer, llm, tools, counter)


def get_mcp_service(
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> McpService:
    return McpService(db, McpRepository(db))


def get_mall_graph_service(
    request: Request,
    counter: Annotated[TokenCounter, Depends(get_token_counter)],
) -> MallGraphService:
    return MallGraphService(
        # request.app.state.graph["mall_graph"],
        request.app.state.graph["mall_multi_graph"],
        session_factory=SessionFactory,
        counter=counter,
        approval_store=getattr(request.app.state, "approval_store", None),
        memory_worker=getattr(request.app.state, "memory_worker", None),
    )
