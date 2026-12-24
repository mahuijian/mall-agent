import asyncio
import logging
from typing import AsyncGenerator

from langchain_core.messages import HumanMessage, AIMessageChunk

from mall_agent.langgraph.day2_fastapi_sse_server import ChatStreamRequest, NODE_DISPLAY_NAMES
from fastapi import Request, APIRouter
from fastapi.responses import StreamingResponse

from mall_agent.rag.rag_generator import _sse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/after-sales", tags=["多模式流式 SSE 接口"])


@router.post("/chat/stream", summary="Checkpoint 状态持久化、时间旅行与多维流式输出")
async def stream_after_sales_chat(req: ChatStreamRequest, request: Request):
    graph = request.app.state.graph["day_2_sse_graph"]
    config = {"configurable": {"thread_id": req.thread_id}}
    inputs = {"messages": [HumanMessage(content=req.message)]}

    logger.info(f"inputs: {inputs}")
    logger.info(f"config: {config}")

    async def event_generator() -> AsyncGenerator[str, None]:
        try:
            # 同时订阅三种流模式，每次迭代解包 (mode, chunk) 二元组
            async for mode, chunk in graph.astream(
                    inputs,
                    config=config,
                    stream_mode=["updates", "messages", "custom"],
            ):
                # 客户端主动断开连接时及时终止推理，节省 Token 与算力
                if await request.is_disconnected():
                    break

                # 1) 处理节点内部通过 get_stream_writer() 主动发射的细粒度进度
                if mode == "custom":
                    yield _sse(
                        event="step_progress",
                        data={
                            "type": "intra_node_progress",
                            "thread_id": req.thread_id,
                            **chunk,
                        },
                    )

                # 2) 处理每个节点执行结束并落库 Checkpoint 后的里程碑通知
                elif mode == "updates":
                    for node_name, state_delta in chunk.items():
                        summary = {"node": node_name, "title": NODE_DISPLAY_NAMES.get(node_name, node_name)}
                        # 选择性将非敏感业务摘要推给前端渲染卡片（如赔付金额预览）
                        if "refund_plan" in state_delta:
                            summary["refund_plan"] = state_delta["refund_plan"]
                        yield _sse(
                            event="step_progress",
                            data={"type": "node_completed", **summary},
                        )

                # 3) 处理 LLM 逐字 Token 流（严格过滤，仅放行最终回复节点 generate_reply！）
                elif mode == "messages":
                    msg_chunk, metadata = chunk
                    if (
                            metadata.get("langgraph_node") == "generate_reply"
                            and isinstance(msg_chunk, AIMessageChunk)
                            and msg_chunk.content
                    ):
                        yield _sse(
                            event="token_delta",
                            data={
                                "node": "generate_reply",
                                "delta": msg_chunk.content,
                            },
                        )

            # 流结束前查询最新快照 ID，下发给前端用于会话追踪或线上问题回放定位
            latest_state = await graph.aget_state(config)
            latest_ckpt_id = latest_state.config["configurable"].get("checkpoint_id")
            yield _sse(
                event="stream_end",
                data={"thread_id": req.thread_id, "checkpoint_id": latest_ckpt_id},
            )

        except asyncio.CancelledError:
            # 前端取消请求（AbortController.abort()）属于正常生命周期，静默退出
            raise
        except Exception as exc:
            logger.info(exc)
            yield _sse(
                event="error",
                data={"code": "AGENT_EXECUTION_ERROR", "message": str(exc)},
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
