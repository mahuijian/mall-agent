"""FastAPI 应用工厂与应用对象。

没有 main 函数，由 uvicorn 直接加载模块中的 app 对象：
    uv run uvicorn mall_agent.main:app --reload
"""
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from mall_agent.api.deps import get_token_counter
from mall_agent.api.v1.router import api_router
from mall_agent.core.config import get_settings
from mall_agent.core.exception_handlers import register_exception_handlers
from mall_agent.core.logging import setup_logging
from mall_agent.core.middleware import install_request_id_middleware
from mall_agent.infrastructure.db.session import engine
from mall_agent.services.chat_service import static_prefix_tokens

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.app.log_level)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # 启动检查：静态前缀不足 1024 Token 时，前缀缓存无法生效，提前告警
        tokens = static_prefix_tokens(get_token_counter())
        if tokens < settings.agent.cache_prefix_min_tokens:
            logger.warning("静态前缀仅 %d Token，低于缓存最小长度 %d，Prompt Caching 不会生效",
                           tokens, settings.agent.cache_prefix_min_tokens)
        yield
        await engine.dispose()        # 关闭时释放连接池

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

    return app


app = create_app()