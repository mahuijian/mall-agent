"""人工审批单仓储（Repository）：基于 t_hitl_approval 表的异步 PostgreSQL 访问与 CAS 抢占。"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mall_agent.infrastructure.db.base import Base
from mall_agent.infrastructure.db.models import HitlApproval
from mall_agent.infrastructure.db.session import SessionFactory, engine


def _local_now_sec() -> datetime:
    """返回不带时区与微秒的本地时间（匹配 timestamp(0)）。"""
    return datetime.now().replace(microsecond=0)


class ApprovalStore:
    """基于 t_hitl_approval 表的审批单存储，使用数据库原子 UPDATE 实现 CAS 抢占。

    说明：审批流通过 StreamingResponse 异步生成器持续运行，生命周期长于单次 HTTP 请求，
    因此按操作粒度从 session_factory 获取并提交独立短事务。
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession] = SessionFactory) -> None:
        self._session_factory = session_factory

    async def ensure_table(self) -> None:
        """确保 t_hitl_approval 表已创建（幂等）。"""
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all, tables=[HitlApproval.__table__])

    async def create_pending(self, thread_id: str, interrupt_id: str, user_id: str, payload: dict) -> None:
        stmt = (
            pg_insert(HitlApproval)
            .values(
                interrupt_id=interrupt_id,
                thread_id=thread_id,
                user_id=user_id,
                payload=payload,
                status="PENDING",
            )
            .on_conflict_do_nothing(index_elements=["interrupt_id"])
        )
        async with self._session_factory() as db, db.begin():
            await db.execute(stmt)

    async def try_claim(self, interrupt_id: str, reviewer_id: str, decisions: list[dict]) -> bool:
        """CAS：PENDING -> PROCESSING，只有一个审批人能抢到。"""
        now = _local_now_sec()
        stmt = (
            sql_update(HitlApproval)
            .where(HitlApproval.interrupt_id == interrupt_id, HitlApproval.status == "PENDING")
            .values(
                status="PROCESSING",
                reviewer_id=reviewer_id,
                decisions=decisions,
                decided_at=now,
                updated_at=now,
            )
            .returning(HitlApproval.interrupt_id)
        )
        async with self._session_factory() as db, db.begin():
            claimed = (await db.execute(stmt)).scalar_one_or_none()
            return claimed is not None

    async def finish(self, interrupt_id: str, ok: bool) -> None:
        new_status = "DONE" if ok else "PENDING"  # 失败退回 PENDING，允许重试
        stmt = (
            sql_update(HitlApproval)
            .where(HitlApproval.interrupt_id == interrupt_id)
            .values(status=new_status, updated_at=_local_now_sec())
        )
        async with self._session_factory() as db, db.begin():
            await db.execute(stmt)

    async def list_pending(self) -> list[dict]:
        stmt = (
            select(HitlApproval)
            .where(HitlApproval.status == "PENDING")
            .order_by(HitlApproval.created_at.desc())
        )
        async with self._session_factory() as db:
            rows = (await db.execute(stmt)).scalars().all()
        return [
            {
                "thread_id": r.thread_id,
                "interrupt_id": r.interrupt_id,
                "user_id": r.user_id,
                "payload": r.payload,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
