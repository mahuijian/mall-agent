"""LangGraph BaseStore 工厂：支持本地开发 InMemoryStore 与生产级 PostgreSQL (pgvector) 无缝切换。"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.store.base import BaseStore, IndexConfig
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres.aio import AsyncPostgresStore

BGE_M3_DIMS = 1024


def build_bge_index_config(embed_model: Any) -> IndexConfig:
    """将项目中已预热的 SentenceTransformer(BAAI/bge-m3) 适配为 LangGraph Store 异步向量索引。

    fields=["search_text"] 表示只对写入 JSON 中的 `search_text` 字段计算向量，
    忽略 updated_at / source_thread_id 等噪音元数据字段。
    """

    async def aembed_texts(texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vecs = await asyncio.to_thread(
            embed_model.encode,
            texts,
            normalize_embeddings=True,
        )
        return [v.tolist() for v in vecs]

    return {
        "dims": BGE_M3_DIMS,
        "embed": aembed_texts,
        "fields": ["search_text"],
    }


def create_in_memory_store(embed_model: Any) -> InMemoryStore:
    """单元测试与本地快速验证用：纯内存向量 + KV 存储，接口与生产版 100% 一致。"""
    return InMemoryStore(index=build_bge_index_config(embed_model))


@asynccontextmanager
async def create_postgres_store(
    pg_dsn: str,
    embed_model: Any,
) -> AsyncIterator[AsyncPostgresStore]:
    """生产环境用：基于 PostgreSQL + pgvector 的持久化跨实例共享 Store。

    挂载在 FastAPI lifespan 中：
        async with create_postgres_store(pg_dsn, embed_model) as memory_store:
            ...
    """
    index_cfg = build_bge_index_config(embed_model)
    async with AsyncPostgresStore.from_conn_string(pg_dsn, index=index_cfg) as store:
        # 自动建表（store 表 + store_vectors 向量索引表，首次运行幂等初始化）
        await store.setup()
        yield store