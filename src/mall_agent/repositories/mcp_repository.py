"""MCP 服务配置仓储（Repository）。"""
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mall_agent.infrastructure.db.base import Base
from mall_agent.infrastructure.db.models import McpServer
from mall_agent.infrastructure.db.session import engine


async def ensure_mcp_table() -> None:
    """确保 t_mcp_server 表已创建（幂等）。"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[McpServer.__table__])


class McpRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def create(self, server: McpServer) -> McpServer:
        self._db.add(server)
        await self._db.flush()
        return server

    async def get_by_id(self, server_id: uuid.UUID) -> McpServer | None:
        return await self._db.get(McpServer, server_id)

    async def get_by_name(self, name: str) -> McpServer | None:
        stmt = select(McpServer).where(McpServer.name == name).limit(1)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_servers(
        self,
        *,
        enabled: bool | None = None,
        keyword: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[McpServer], int]:
        conditions = []
        if enabled is not None:
            conditions.append(McpServer.enabled == enabled)
        if keyword:
            pattern = f"%{keyword.strip()}%"
            conditions.append(
                or_(
                    McpServer.name.ilike(pattern),
                    McpServer.display_name.ilike(pattern),
                    McpServer.description.ilike(pattern),
                )
            )

        count_stmt = select(func.count()).select_from(McpServer).where(*conditions)
        total = int((await self._db.execute(count_stmt)).scalar_one())
        if total == 0:
            return [], 0

        stmt = (
            select(McpServer)
            .where(*conditions)
            .order_by(McpServer.created_at.desc(), McpServer.name.asc())
            .offset(offset)
            .limit(limit)
        )
        rows = list((await self._db.execute(stmt)).scalars().all())
        return rows, total

    async def delete(self, server: McpServer) -> None:
        await self._db.delete(server)
        await self._db.flush()
