"""数据库引擎、会话工厂与请求级依赖。"""
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mall_agent.core.config import get_settings

_settings = get_settings()
_db = _settings.db

engine = create_async_engine(
    _db.url,
    pool_size=_db.pool_size,
    max_overflow=_db.max_overflow,
    pool_timeout=_db.pool_timeout_seconds,   # 等待连接超时，不无限排队
    pool_recycle=_db.pool_recycle_seconds,   # 定期回收连接
    pool_pre_ping=True,                      # 取连接前探活，数据库重启后不拿死连接
    echo=_db.echo_sql,
    connect_args={
        "ssl": _db.ssl_mode,                 # asyncpg 接受字符串形式的 SSL 模式
        "server_settings": {                 # 服务端参数必须是字符串
            "statement_timeout": str(_db.statement_timeout_ms),
            "application_name": _settings.app.name,   # 在 pg_stat_activity 中可识别
        },
    },
)

# expire_on_commit=False：提交后仍可读取属性，避免异步下的懒加载报错
SessionFactory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：每个请求一个 Session，请求结束自动关闭。
    事务边界不在这里，由 Service 层用 `async with db.begin()` 声明。"""
    async with SessionFactory() as session:
        yield session