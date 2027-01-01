"""FastAPI 应用工厂与应用对象。

没有 main 函数，由 uvicorn 直接加载模块中的 app 对象：
    uv run uvicorn mall_agent.main:app --reload
"""
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from openai import AsyncOpenAI
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from qdrant_client import QdrantClient
from sentence_transformers import SentenceTransformer

from mall_agent.agent.rag_tools import KnowledgeToolService, build_rag_tools
from mall_agent.api.deps import get_token_counter
from mall_agent.api.router import api_router
from mall_agent.core.config import get_settings
from mall_agent.core.exception_handlers import register_exception_handlers
from mall_agent.core.log_config import setup_logging
from mall_agent.core.mall_graph import build_mall_graph
from mall_agent.core.middleware import install_request_id_middleware
from mall_agent.infrastructure.db.session import engine
from mall_agent.infrastructure.llm.client import LLMClient
from mall_agent.langgraph.day2_fastapi_sse_server import create_ecommerce_graph
from mall_agent.langgraph.graph import build_graph as build_approval_graph
from mall_agent.memory.long_term.background_worker import BackgroundMemoryWorker
from mall_agent.memory.long_term.manager import LongTermMemoryManager
from mall_agent.memory.long_term.store_factory import create_postgres_store_from_pool
from mall_agent.multi_agent.assembly import build_mall_multi_agent
from mall_agent.rag.hybrid_search import USE_LOCAL_RERANKER, HybridRetriever
from mall_agent.rag.ingest import MODEL_NAME
from mall_agent.rag.query_rewriter import QueryRewriter
from mall_agent.rag.rag_generator import RagGenerator
from mall_agent.rag.reranker import LocalCrossEncoderReranker, NoopReranker
from mall_agent.repositories.approval_repository import ApprovalStore
from mall_agent.repositories.mcp_repository import ensure_mcp_table
from mall_agent.services.chat_service import static_prefix_tokens
from mall_agent.services.mcp_service import load_enabled_mcp_tools

logger = logging.getLogger(__name__)
_WEB_DIST_DIR = Path(__file__).resolve().parents[2] / "web" / "dist"


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.app.log_level)
    pg_dsn = settings.db.url.replace("postgresql+asyncpg://", "postgresql://", 1)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # 启动检查：静态前缀不足 1024 Token 时，前缀缓存无法生效，提前告警
        tokens = static_prefix_tokens(get_token_counter())
        if tokens < settings.agent.cache_prefix_min_tokens:
            logger.warning("静态前缀仅 %d Token，低于缓存最小长度 %d，Prompt Caching 不会生效",
                           tokens, settings.agent.cache_prefix_min_tokens)

        # 初始化 RAG 依赖：供 /api/v1/rag/ask/stream 从 app.state 读取
        qdrant = QdrantClient(url=settings.rag.qdrant_url)
        embed_model = SentenceTransformer(MODEL_NAME)
        reranker = LocalCrossEncoderReranker() if USE_LOCAL_RERANKER else NoopReranker()
        # 向量数据库
        retriever = HybridRetriever(
            qdrant=qdrant,
            embed_model=embed_model,
            reranker=reranker,
        )
        openai_client = AsyncOpenAI(
            api_key=settings.llm.api_key.get_secret_value(),
            base_url=settings.llm.base_url or None,
            timeout=settings.llm.timeout_seconds,
            max_retries=settings.llm.max_retries,
        )
        approval_llm = ChatOpenAI(
            api_key=settings.llm.api_key.get_secret_value(),
            base_url=settings.llm.base_url or None,
            model=settings.llm.chat_model,
            temperature=settings.llm.chat_temperature,
            streaming=True,
        )

        # 1. 结构化/内部推理模型：关闭 streaming
        struct_llm = ChatOpenAI(
            api_key=settings.llm.api_key.get_secret_value(),
            base_url=settings.llm.base_url or None,
            model=settings.llm.chat_model,
            temperature=0.0,
            streaming=False,
            disable_streaming=True,  # 双重保险，防止被外层 graph.astream 强制切回流式
        )

        # 2. 面向用户的最终回复模型：保持 streaming=True
        reply_llm = ChatOpenAI(
            api_key=settings.llm.api_key.get_secret_value(),
            base_url=settings.llm.base_url or None,
            model=settings.llm.chat_model,
            temperature=settings.llm.chat_temperature,
            streaming=True,
        )

        app.state.rag_generator = RagGenerator(
            retriever=retriever,
            openai_client=openai_client,
            query_rewriter=QueryRewriter(LLMClient(settings.llm)),
        )

        app.state.qdrant = qdrant
        app.state.retriever = retriever

        pg_pool = AsyncConnectionPool(
            conninfo=pg_dsn,
            min_size=1,
            max_size=settings.db.pool_size,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
        )
        try:
            async with pg_pool:
                await pg_pool.open(wait=True)
                checkpointer = AsyncPostgresSaver(pg_pool)
                await checkpointer.setup()
                memory_store = await create_postgres_store_from_pool(pg_pool, embed_model)

                app.state.approval_store = ApprovalStore()
                await app.state.approval_store.ensure_table()
                await ensure_mcp_table()

                mcp_tools = await load_enabled_mcp_tools()
                rag_tools = build_rag_tools(
                    KnowledgeToolService(
                        retriever=retriever,
                        qdrant=qdrant,
                        tenant_id=settings.rag.tenant,
                    )
                )
                # 测试使用
                # memory_store = create_in_memory_store(embed_model)
                ltm_manager = LongTermMemoryManager(store=memory_store, consolidator_llm=struct_llm)
                app.state.memory_store = memory_store
                app.state.memory_worker = BackgroundMemoryWorker(ltm_manager, max_concurrency=4)

                app.state.graph = {
                    "day_2_sse_graph": create_ecommerce_graph(checkpointer),
                    "day_3_approvals_graph": build_approval_graph(checkpointer, approval_llm),
                    # "mall_graph": build_mall_graph(mcp_tools, checkpointer, approval_llm, approval_llm),
                    "mall_multi_graph": build_mall_multi_agent(
                        mcp_tools=mcp_tools,
                        local_tools=rag_tools,
                        checkpointer=checkpointer,
                        router_llm=struct_llm,
                        main_llm=reply_llm,
                        sub_llm=struct_llm,
                        embed_model=embed_model,
                        memory_store=memory_store,
                    ),
                }
                try:
                    yield
                finally:
                    # 必须在退出 pg_pool 之前排空后台记忆任务，避免连接提前关闭导致写入失败
                    await app.state.memory_worker.aclose()
        finally:
            await openai_client.close()
            qdrant.close()
            await engine.dispose()  # 关闭时释放连接池

    app = FastAPI(title=settings.app.display_name, version=settings.app.version,
                  lifespan=lifespan)
    # 透传requestId
    install_request_id_middleware(app)
    register_exception_handlers(app)
    app.add_middleware(CORSMiddleware, allow_origins=settings.security.cors_origins,
                       allow_methods=["*"], allow_headers=["*"])
    app.include_router(api_router, prefix="/api/v1")

    @app.get("/healthz", tags=["运维"], summary="健康检查")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    if _WEB_DIST_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(_WEB_DIST_DIR), html=True), name="web")

    return app


app = create_app()
