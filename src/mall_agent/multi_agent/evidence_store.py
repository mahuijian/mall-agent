"""原始工具报文证据库：审计可回查，但不进入任何 LLM 上下文。

生产环境替换为 PG 表 / 对象存储（OSS），按 thread_id 分区并设置 TTL。
"""
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import uuid4


class EvidenceStore(Protocol):
    """≈ Java 的 interface。Protocol 是结构化类型：只要方法签名对得上就算实现，不需要 implements。"""

    async def save(self, *, agent: str, tool_name: str, content: str) -> str: ...


class InMemoryEvidenceStore:
    def __init__(self) -> None:
        self._data: dict[str, dict[str, Any]] = {}

    async def save(self, *, agent: str, tool_name: str, content: str) -> str:
        ref = f"ev_{agent}_{uuid4().hex[:8]}"
        self._data[ref] = {
            "agent": agent,
            "tool_name": tool_name,
            "content": content,
            "size": len(content),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        return ref

    def get(self, ref: str) -> dict[str, Any] | None:
        return self._data.get(ref)
