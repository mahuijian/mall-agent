"""全局异常处理"""
from openai import APITimeoutError, APIError, AuthenticationError, OpenAIError

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from mall_agent.core.exceptions import AppError, ErrorCode
from mall_agent.core.log_config import request_id_ctx

logger = logging.getLogger(__name__)


def _envelope(code: int, message: str) -> dict:
    return {"code": int(code), "message": message, "data": None,
            "request_id": request_id_ctx.get()}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=_envelope(exc.code, exc.message))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # 不回传 exc.errors() 的原始输入，避免把用户数据原样返回
        return JSONResponse(status_code=422,
                            content=_envelope(ErrorCode.PARAM_INVALID, "参数校验失败"))

    @app.exception_handler(OpenAIError)
    async def openai_exception_handler(request: Request, exc: OpenAIError):
        # logger.error(f"[OpenAI SDK Error] URL: {request.url.path} | Detail: {str(exc)}")

        return JSONResponse(status_code=status.HTTP_502_BAD_GATEWAY,
                            content={
                                "code": 50201,
                                "message": "上游大模型服务请求异常",
                                "detail": str(exc) if app.debug else None,
                            },
                            )

    @app.exception_handler(APITimeoutError)
    async def openai_exception_handler(request: Request, exc: APITimeoutError):
        # logger.error(f"[OpenAI SDK Error] URL: {request.url.path} | Detail: {str(exc)}")

        return JSONResponse(status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                            content={
                                "code": 50202,
                                "message": "上游大模型推理超时，请稍后重试或转人工队列",
                                "detail": str(exc) if app.debug else None,
                            },
                            )

    @app.exception_handler(APIError)
    async def openai_exception_handler(request: Request, exc: APIError):
        # logger.error(f"[OpenAI SDK Error] URL: {request.url.path} | Detail: {str(exc)}")

        return JSONResponse(status_code=status.HTTP_502_BAD_GATEWAY,
                            content={
                                "code": 50203,
                                "message": "上游大模型服务调用失败:",
                                "detail": str(exc) if app.debug else None,
                            },
                            )

    @app.exception_handler(AuthenticationError)
    async def openai_exception_handler(request: Request, exc: AuthenticationError):
        # logger.error(f"[OpenAI SDK Error] URL: {request.url.path} | Detail: {str(exc)}")

        return JSONResponse(status_code=exc.status_code,
                            content={
                                "code": 50204,
                                "message": exc.message,
                                "detail": str(exc) if app.debug else None,
                            },
                            )

    @app.exception_handler(Exception)
    async def handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("未处理异常")  # 完整栈只进日志，不返回给客户端
        return JSONResponse(status_code=500,
                            content=_envelope(ErrorCode.INTERNAL_ERROR, "系统繁忙，请稍后重试"))
