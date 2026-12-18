"""会话与消息的仓储（Repository）。

职责边界：
- 只负责读写数据库，不做摘要、裁剪等业务决策（便于单测）。
- 不管理事务。事务由 Service 层的 `async with db.begin()` 控制。
"""
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mall_agent.infrastructure.db.models import ChatMessage, ChatSession, LlmCallLog
from mall_agent.infrastructure.llm.client import LLMResult
from mall_agent.memory.token_counter import TokenCounter


class ChatRepository:
    def __init__(self, db: AsyncSession, counter: TokenCounter) -> None:
        self._db = db
        self._counter = counter

    async def create_session(self, user_id: int, title: str | None) -> ChatSession:
        session = ChatSession(user_id=user_id, title=title)
        self._db.add(session)
        await self._db.flush()          # flush 后即可拿到主键
        return session

    async def get_session(self, session_id: uuid.UUID) -> ChatSession | None:
        return await self._db.get(ChatSession, session_id)

    async def list_sessions_by_user(
        self,
        user_id: int,
        *,
        status: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[ChatSession], int]:
        """按用户分页查询会话列表，按最近更新时间倒序返回 (当前页记录, 总条数)。"""
        conditions = [ChatSession.user_id == user_id]
        if status is not None:
            conditions.append(ChatSession.status == status)

        count_stmt = select(func.count()).select_from(ChatSession).where(*conditions)
        total = int((await self._db.execute(count_stmt)).scalar_one())
        if total == 0:
            return [], 0

        stmt = (
            select(ChatSession)
            .where(*conditions)
            .order_by(ChatSession.updated_at.desc(), ChatSession.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        sessions = list((await self._db.execute(stmt)).scalars().all())
        return sessions, total

    async def get_session_for_update(self, session_id: uuid.UUID) -> ChatSession | None:
        """SELECT ... FOR UPDATE：同一会话的并发请求排队执行，防止历史顺序错乱。"""
        stmt = select(ChatSession).where(ChatSession.id == session_id).with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def delete_session(self, session: ChatSession) -> None:
        """物理删除会话（关联消息通过外键 ON DELETE CASCADE 自动清理，调用日志置空）。"""
        await self._db.delete(session)

    async def list_active_messages(self, session_id: uuid.UUID) -> list[ChatMessage]:
        """读取未归档消息，按自增 ID 排序，即时间顺序。"""
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id, ChatMessage.is_archived.is_(False))
            .order_by(ChatMessage.id)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def append_messages(self, session_id: uuid.UUID, messages: Iterable[dict[str, Any]]) -> None:
        """整轮消息批量写入。调用方保证在同一事务中，失败整体回滚。"""
        self._db.add_all([
            ChatMessage(
                session_id=session_id,
                role=m["role"],
                content=m.get("content"),
                tool_calls=m.get("tool_calls"),
                tool_call_id=m.get("tool_call_id"),
                name=m.get("name"),
                token_count=self._counter.count_message(m),
            )
            for m in messages
        ])

    async def archive_and_update_summary(self, session: ChatSession, message_ids: list[int],
                                         summary: str) -> None:
        """摘要压缩：旧消息软归档 + 更新会话摘要，同一事务完成。"""
        if message_ids:
            await self._db.execute(
                update(ChatMessage).where(ChatMessage.id.in_(message_ids)).values(is_archived=True))
        session.summary = summary
        session.summary_version += 1

    async def add_llm_call_log(self, session_id: uuid.UUID, purpose: str, result: LLMResult) -> None:
        u = result.usage
        self._db.add(LlmCallLog(
            session_id=session_id,
            model=result.model,
            purpose=purpose,
            prompt_tokens=u.prompt_tokens,
            cached_tokens=u.cached_tokens,
            cache_write_tokens=u.cache_write_tokens,
            completion_tokens=u.completion_tokens,
            latency_ms=result.latency_ms,
        ))