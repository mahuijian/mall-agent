"""请求 ID 中间件：入口生成或透传 X-Request-Id，写入上下文并回写响应头。"""
import uuid

from fastapi import FastAPI, Request

from mall_agent.core.log_config import request_id_ctx


def install_request_id_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        # 网关已生成 ID 时直接透传，便于跨服务追踪
        rid = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        token = request_id_ctx.set(rid)
        try:
            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)
        response.headers["X-Request-Id"] = rid
        return response