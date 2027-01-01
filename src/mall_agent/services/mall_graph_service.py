"""商城排障智能体（mall_graph）业务编排服务。

职责边界：
- 负责校验会话审批状态、组装 LangGraph 输入与恢复命令。
- 负责将用户消息、工具结果与最终回复持久化到 t_chat_session / t_chat_message。
- 负责将多路流式输出翻译为标准 SSE 事件序列，不依赖 FastAPI Request 对象。
"""
import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mall_agent.core.exceptions import AppError, ErrorCode
from mall_agent.core.log_config import request_id_ctx
from mall_agent.infrastructure.db.models import ChatSession
from mall_agent.memory.long_term.background_worker import BackgroundMemoryWorker
from mall_agent.memory.token_counter import TokenCounter
from mall_agent.repositories.approval_repository import ApprovalStore
from mall_agent.repositories.chat_repository import ChatRepository
from mall_agent.schemas.mall_graph import ApprovalDecisionItem

logger = logging.getLogger(__name__)

NODE_DISPLAY_NAMES = {
    # mall_graph
    "router": "意图分流完成",
    "fast_qa": "快速问答完成",
    "rag_manual_worker": "排障手册检索完成",
    "mcp_data_worker": "订单与网关数据核验完成",
    "synthesize_and_plan": "排障分析与方案生成完成",
    "guardrail": "安全护栏校验完成",
    "human_review": "人工审批处理完成",
    "mcp_tools": "MCP 工具执行完成",
    "handoff": "已转接人工客服",
    # mall_multi_graph
    "intake": "会话要素提取完成",
    "supervisor": "主管调度完成",
    "knowledge_agent": "知识专员查询完成",
    "data_agent": "数据专员核查完成",
    "order_agent": "订单专员执行完成",
    "respond": "客服回复生成完成",
    "handoff_human": "已转接人工专员",
    "skill_loader": "技能 SOP 加载完成",
}
STREAMING_REPLY_NODES = {"fast_qa", "synthesize_and_plan", "respond"}


def format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def resolve_session_id(thread_id: str) -> uuid.UUID:
    """将 thread_id 稳定映射为 t_chat_session.id (UUID)。"""
    try:
        return uuid.UUID(thread_id)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_URL, f"mall_graph:{thread_id}")


def parse_user_id(user_id: str) -> int:
    try:
        uid = int(user_id)
    except ValueError as exc:
        raise AppError(ErrorCode.PARAM_INVALID, "user_id 必须为正整数", http_status=400) from exc
    if uid <= 0:
        raise AppError(ErrorCode.PARAM_INVALID, "user_id 必须为正整数", http_status=400)
    return uid


class MallGraphService:
    def __init__(
            self,
            graph: Any,
            *,
            session_factory: async_sessionmaker[AsyncSession] | None = None,
            counter: TokenCounter | None = None,
            approval_store: ApprovalStore | None = None,
            memory_worker: BackgroundMemoryWorker | None = None,
    ) -> None:
        self._graph = graph
        self._session_factory = session_factory
        self._counter = counter
        self._approval_store = approval_store
        self._memory_worker = memory_worker

    async def _save_user_turn(self, thread_id: str, user_id: str, message: str) -> uuid.UUID | None:
        if self._session_factory is None or self._counter is None:
            return None

        session_id = resolve_session_id(thread_id)
        uid = parse_user_id(user_id)
        async with self._session_factory() as db, db.begin():
            repo = ChatRepository(db, self._counter)
            session = await repo.get_session(session_id)
            if session is None:
                session = ChatSession(
                    id=session_id,
                    user_id=uid,
                    channel="mall_graph",
                    title=message[:64],
                )
                db.add(session)
                await db.flush()
            await repo.append_messages(session_id, [{"role": "user", "content": message}])
        logger.info(
            "会话消息已落库 role=user thread_id=%s session_id=%s user_id=%s",
            thread_id, session_id, uid,
        )
        return session_id

    async def _save_assistant_turn(
            self,
            session_id: uuid.UUID | None,
            messages: list[dict[str, Any]],
    ) -> None:
        if session_id is None or not messages or self._session_factory is None or self._counter is None:
            return
        async with self._session_factory() as db, db.begin():
            repo = ChatRepository(db, self._counter)
            await repo.append_messages(session_id, messages)
        logger.info("会话消息已落库 session_id=%s count=%d roles=%s", session_id, len(messages),
                    [m["role"] for m in messages])

    async def start_chat(
            self,
            *,
            thread_id: str,
            user_id: str,
            message: str,
            tenant_id: str | None = None,
            user_role: str = "customer",
            is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[str]:
        configurable: dict[str, Any] = {
            "thread_id": thread_id,
            "user_id": user_id,
            "user_role": user_role,
        }
        if tenant_id:
            configurable["tenant_id"] = tenant_id
        config = {"configurable": configurable}
        snap = await self._graph.aget_state(config)
        owner = (snap.values or {}).get("user_id") if snap else None
        if owner and str(owner) != str(user_id):
            logger.warning("拒绝越权访问会话 thread_id=%s owner=%s requester=%s", thread_id, owner, user_id)
            raise AppError(ErrorCode.SESSION_FORBIDDEN, "无权访问该会话", http_status=403)
        if snap and snap.tasks and snap.tasks[0].interrupts:
            logger.warning("会话存在待审批操作，拒绝继续对话 thread_id=%s user_id=%s", thread_id, user_id)
            raise AppError(
                ErrorCode.APPROVAL_PENDING,
                "该会话有待审批的高危操作，审批完成前不能继续对话",
                http_status=409,
            )

        logger.info(
            "开始排障对话 thread_id=%s tenant_id=%s user_id=%s role=%s msg_len=%d",
            thread_id, tenant_id or "-", user_id, user_role, len(message),
        )
        graph_input = {"messages": [HumanMessage(message)], "user_id": user_id}
        return self._stream_events(
            graph_input,
            config,
            user_message=message,
            user_id=user_id,
            is_disconnected=is_disconnected,
        )

    async def prepare_resume_stream(
            self,
            *,
            thread_id: str,
            reviewer_id: str,
            decisions: list[ApprovalDecisionItem],
            is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[str]:
        snap = await self._graph.aget_state({"configurable": {"thread_id": thread_id}})
        if not (snap.tasks and snap.tasks[0].interrupts):
            logger.warning("审批恢复被拒绝：无待审批操作 thread_id=%s reviewer_id=%s", thread_id, reviewer_id)
            raise AppError(
                ErrorCode.APPROVAL_NOT_PENDING,
                "该会话当前没有待审批操作",
                http_status=409,
            )

        logger.info(
            "恢复人工审批执行 thread_id=%s reviewer_id=%s decisions=%d",
            thread_id, reviewer_id, len(decisions),
        )

        configurable: dict[str, Any] = {"thread_id": thread_id}
        if snap.values and snap.values.get("user_id"):
            configurable["user_id"] = snap.values["user_id"]
        config = {"configurable": configurable}

        resume_cmd = Command(
            resume={
                "reviewer_id": reviewer_id,
                "decisions": [d.model_dump(exclude_none=True) for d in decisions],
            }
        )
        session_id = resolve_session_id(thread_id) if self._session_factory is not None else None
        return self._stream_events(
            resume_cmd,
            config,
            session_id=session_id,
            is_disconnected=is_disconnected,
        )

    async def _stream_events(
            self,
            graph_input: Any,
            config: dict[str, Any],
            *,
            session_id: uuid.UUID | None = None,
            user_message: str | None = None,
            user_id: str | None = None,
            is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[str]:
        thread_id = config["configurable"]["thread_id"]
        tenant_id = str((config.get("configurable") or {}).get("tenant_id") or "8888")
        t0 = time.perf_counter()
        if user_message is not None and user_id is not None:
            session_id = await self._save_user_turn(thread_id, user_id, user_message)

        yield format_sse("run_started", {"thread_id": thread_id})

        assistant_chunks: list[str] = []
        tool_messages: list[dict[str, Any]] = []
        status: str | None = None
        snapshot: Any = None

        try:
            async for mode, chunk in self._graph.astream(
                    graph_input,
                    config,
                    stream_mode=["messages", "updates", "custom"],
            ):
                if is_disconnected is not None and await is_disconnected():
                    logger.info("客户端已断开，终止流式执行 thread_id=%s", thread_id)
                    return

                if mode == "messages":
                    msg, meta = chunk
                    node_name = meta.get("langgraph_node")
                    if (
                            node_name in STREAMING_REPLY_NODES
                            and isinstance(msg, AIMessageChunk)
                            and msg.content
                    ):
                        text = msg.content if isinstance(msg.content, str) else str(msg.content)
                        assistant_chunks.append(text)
                        yield format_sse("token", {"node": node_name, "text": text})

                elif mode == "custom":
                    yield format_sse("progress", chunk if isinstance(chunk, dict) else {"data": chunk})

                elif mode == "updates":
                    if "__interrupt__" in chunk:
                        current_uid = str((config.get("configurable") or {}).get("user_id") or user_id or "")
                        for intr in chunk["__interrupt__"]:
                            saved = False
                            if self._approval_store is not None:
                                try:
                                    await self._approval_store.create_pending(
                                        thread_id, intr.id, current_uid, intr.value
                                    )
                                    saved = True
                                except Exception:  # noqa: BLE001
                                    logger.exception(
                                        "审批单落库失败 thread_id=%s interrupt_id=%s", thread_id, intr.id
                                    )
                            logger.info(
                                "触发人工审批中断 thread_id=%s interrupt_id=%s user_id=%s saved=%s",
                                thread_id, intr.id, current_uid, saved,
                            )
                            yield format_sse(
                                "interrupt",
                                {
                                    "thread_id": thread_id,
                                    "interrupt_id": intr.id,
                                    "payload": intr.value,
                                },
                            )
                        continue

                    for node, update in chunk.items():
                        yield format_sse(
                            "node_completed",
                            {
                                "node": node,
                                "title": NODE_DISPLAY_NAMES.get(node, node),
                            },
                        )
                        if not isinstance(update, dict):
                            continue
                        if node == "mcp_tools":
                            for m in update.get("messages", []):
                                if isinstance(m, ToolMessage):
                                    content = m.content if isinstance(m.content, str) else str(m.content)
                                    tool_messages.append(
                                        {
                                            "role": "tool",
                                            "content": content,
                                            "tool_call_id": m.tool_call_id,
                                            "name": m.name,
                                        }
                                    )
                                    yield format_sse(
                                        "tool_result",
                                        {
                                            "tool": m.name,
                                            "tool_call_id": m.tool_call_id,
                                            "status": m.status,
                                            "content": content,
                                        },
                                    )
                        elif node in ("handoff", "handoff_human"):
                            for m in update.get("messages", []):
                                if isinstance(m, AIMessage) and m.content:
                                    text = m.content if isinstance(m.content, str) else str(m.content)
                                    assistant_chunks.append(text)
                                    yield format_sse("token", {"node": node, "text": text})

            snapshot = await self._graph.aget_state(config)
            is_interrupted = bool(snapshot.tasks and snapshot.tasks[0].interrupts)
            status = "WAITING_APPROVAL" if is_interrupted else "COMPLETED"
            ckpt_id = snapshot.config["configurable"].get("checkpoint_id")
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            logger.info(
                "流式执行完成 thread_id=%s status=%s elapsed_ms=%d tool_count=%d reply_chars=%d ckpt=%s",
                thread_id, status, elapsed_ms, len(tool_messages),
                sum(len(c) for c in assistant_chunks), ckpt_id,
            )
            yield format_sse(
                "done",
                {
                    "thread_id": thread_id,
                    "status": status,
                    "checkpoint_id": ckpt_id,
                },
            )
        except asyncio.CancelledError:
            logger.info("流式请求被取消 thread_id=%s", thread_id)
            raise
        except Exception:  # noqa: BLE001
            logger.exception("mall_graph stream failed thread_id=%s", thread_id)
            yield format_sse(
                "error",
                {
                    "thread_id": thread_id,
                    "code": int(ErrorCode.INTERNAL_ERROR),
                    "message": "服务繁忙，请稍后重试",
                    "request_id": request_id_ctx.get(),
                },
            )
        finally:
            to_save: list[dict[str, Any]] = list(tool_messages)
            if assistant_chunks:
                to_save.append({"role": "assistant", "content": "".join(assistant_chunks)})
            if to_save:
                try:
                    await self._save_assistant_turn(session_id, to_save)
                except Exception:  # noqa: BLE001
                    logger.exception("保存 mall_graph 会话消息失败 thread_id=%s", thread_id)
            effective_uid = str(
                user_id
                or (config.get("configurable") or {}).get("user_id")
                or ((snapshot.values or {}).get("user_id") if snapshot else "")
                or ""
            )
            if (
                status == "COMPLETED"
                and self._memory_worker is not None
                and assistant_chunks
                and effective_uid
            ):
                final_reply = "".join(assistant_chunks)
                reports_text = "\n".join(
                    str(r) for r in ((snapshot.values or {}).get("reports", []) if snapshot else [])
                )
                transcript = (
                    f"用户(uid={effective_uid}): {user_message or '[审批恢复闭环]'}\n"
                    f"内部核查与审批结论:\n{reports_text}\n"
                    f"最终回复:\n{final_reply}"
                )
                self._memory_worker.submit(
                    tenant_id=tenant_id,
                    user_id=effective_uid,
                    thread_id=thread_id,
                    turn_transcript=transcript,
                    order_no=(snapshot.values or {}).get("order_no") if snapshot else None,
                )
