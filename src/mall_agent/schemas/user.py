"""统一身份上下文模型（RBAC）。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict

UserRole = Literal["user", "admin"]

CROSS_QUERY_ROLES: frozenset[str] = frozenset({"support_agent", "support_admin"})


class CurrentUser(BaseModel):
    """从受信任网关头或 JWT 解析出的当前登录用户上下文。"""

    model_config = ConfigDict(frozen=True)

    user_id: str
    tenant_id: str
    role: UserRole = "user"

    @property
    def can_cross_query_orders(self) -> bool:
        """是否允许在同一租户内跨用户查询订单。"""
        return self.role in CROSS_QUERY_ROLES
