from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mall_agent.infrastructure.db.models import Order


class OrderRepository:
    def __init__(self, db: AsyncSession):
        self._db = db

    async def find_by_user_and_order_no(self, user_id, order_no) -> Order | None:
        stmt = select(Order).where(Order.order_no == order_no, Order.user_id == user_id).limit(1)
        return (await self._db.execute(stmt)).scalar_one_or_none()
