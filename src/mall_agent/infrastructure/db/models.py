import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from mall_agent.infrastructure.db.base import Base, TimestampMixin


class ChatSession(TimestampMixin, Base):
    """会话表：一次客服咨询对应一条记录，summary 保存滚动摘要。"""
    __tablename__ = "t_chat_session"
    __table_args__ = (Index("ix_t_chat_session_user_id", "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="app",
                                         server_default="app")
    title: Mapped[str | None] = mapped_column(String(128))
    summary: Mapped[str | None] = mapped_column(Text)                     # 滚动摘要正文
    summary_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                                 server_default="0")     # 每次压缩 +1
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE",
                                        server_default="ACTIVE")


class ChatMessage(TimestampMixin, Base):
    """消息表：字段与 OpenAI 协议对应，回放时可无损还原。"""
    __tablename__ = "t_chat_message"
    __table_args__ = (
        Index("ix_t_chat_message_session_active", "session_id", "is_archived", "id"),
        CheckConstraint("role IN ('system','user','assistant','tool')", name="role_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("t_chat_session.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str | None] = mapped_column(Text)                     # assistant 发起工具调用时可为空
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB) # assistant 的 tool_calls 原样保存
    tool_call_id: Mapped[str | None] = mapped_column(String(64))         # tool 消息关联的调用 ID
    name: Mapped[str | None] = mapped_column(String(64))
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                             server_default="0")         # 写入时计算，裁剪时直接读取
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                              server_default=text("false"))  # 摘要压缩后软归档


class LlmCallLog(TimestampMixin, Base):
    """LLM 调用日志：用于成本核算和缓存命中率监控。"""
    __tablename__ = "t_llm_call_log"
    __table_args__ = (Index("ix_t_llm_call_log_created_at", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("t_chat_session.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)     # chat / summary
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                                    server_default="0")  # 缓存写入量（部分模型计费）
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class Order(TimestampMixin, Base):
    """订单表：工具查询的数据源。"""
    __tablename__ = "t_order"
    __table_args__ = (Index("ix_t_order_user_id", "user_id"),)

    order_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)  # 金额禁止用 float
    logistics_company: Mapped[str | None] = mapped_column(String(32))
    tracking_no: Mapped[str | None] = mapped_column(String(64))


class HitlApproval(TimestampMixin, Base):
    """人工审批单表：用于 LangGraph HITL 中断挂起与 CAS 抢占恢复。"""
    __tablename__ = "t_hitl_approval"
    __table_args__ = (
        Index("ix_t_hitl_approval_status_created", "status", "created_at"),
        Index("ix_t_hitl_approval_thread_id", "thread_id"),
        CheckConstraint("status IN ('PENDING','PROCESSING','DONE')", name="status_valid"),
    )

    interrupt_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(128), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING",
                                        server_default="PENDING")
    reviewer_id: Mapped[str | None] = mapped_column(String(64))
    decisions: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=lambda: datetime.now().replace(microsecond=0),
        server_default=text("CURRENT_TIMESTAMP(0)"),
        nullable=False,
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=lambda: datetime.now().replace(microsecond=0),
        onupdate=lambda: datetime.now().replace(microsecond=0),
        server_default=text("CURRENT_TIMESTAMP(0)"),
        nullable=False,
    )