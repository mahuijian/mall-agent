"""知识库 RAG 管理接口。"""
import asyncio
from typing import Annotated

from fastapi import APIRouter, Body, Request
from starlette.responses import StreamingResponse

from mall_agent.core.config import get_settings
from mall_agent.core.exceptions import AppError, ErrorCode
from mall_agent.core.responses import ApiResponse
from mall_agent.rag.hybrid_ingest import run_hybrid_ingest
from mall_agent.rag.rag_generator import RagGenerator
from mall_agent.schemas.rag import HybridIngestData, HybridIngestDocResult, HybridIngestRequest, RagChatRequest

router = APIRouter(prefix="/rag", tags=["知识库"])

# 避免并发触发入库导致重复加载 Embedding 模型或本地 Qdrant 文件锁冲突
_ingest_lock = asyncio.Lock()


@router.post(
    "/hybrid-ingest",
    response_model=ApiResponse[HybridIngestData],
    summary="触发混合检索知识库入库",
)
async def trigger_hybrid_ingest(
    body: Annotated[HybridIngestRequest | None, Body()] = None,
) -> ApiResponse[HybridIngestData]:
    tenant = body.tenant if body is not None else None
    try:
        async with _ingest_lock:
            summary = await asyncio.to_thread(run_hybrid_ingest, tenant=tenant)
    except FileNotFoundError as exc:
        raise AppError(ErrorCode.PARAM_INVALID, str(exc), http_status=400) from exc

    return ApiResponse(
        data=HybridIngestData(
            tenant=summary.tenant,
            collection=summary.collection,
            docs_dir=summary.docs_dir,
            total_docs=summary.total_docs,
            results=[
                HybridIngestDocResult(doc_id=item.doc_id, status=item.status)
                for item in summary.results
            ],
        )
    )


@router.post("/ask/stream", summary="流式 RAG 问答")
async def ask_stream(body: RagChatRequest, request: Request) -> StreamingResponse:
    # rag_generator 与 tenant_id 均从服务端可信上下文获取（绝不让前端传 tenant_id 防越权）
    generator: RagGenerator = request.app.state.rag_generator
    tenant_id: str = get_settings().rag.tenant

    return StreamingResponse(
        generator.stream_answer(raw_query = body.message, tenant_id=tenant_id, history=body.history, module=body.module),
        media_type="text/event-stream",
        # X-Accel-Buffering: no 用于禁止 Nginx 缓冲，否则流式打字机效果会被攒成整段一次性吐出
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )