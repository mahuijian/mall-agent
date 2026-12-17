"""生产级检索黄金三步完整管线：Metadata 预过滤 -> Qdrant 双路召回 + RRF -> Rerank 精排 -> 父块去重。"""
from dataclasses import dataclass
import logging
import time

from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

from .bm25 import encode_query_bm25
from .hybrid_ingest import HYBRID_COLLECTION
from .reranker import Reranker

logger = logging.getLogger(__name__)


@dataclass
class SearchHit:
    doc_id: str
    title: str
    section: str
    module: str
    score: float          # Rerank 分数（降级时为 RRF 分数）
    child_text: str       # 命中的子块（用于调试日志与高亮）
    parent_text: str      # 喂给 LLM 的完整父块上下文
    degraded: bool = False


class HybridRetriever:
    """线程安全/协程友好的混合检索服务（应在应用启动 lifespan 中作为单例初始化）。"""

    def __init__(
        self,
        qdrant: QdrantClient,
        embed_model: SentenceTransformer,
        reranker: Reranker,
        collection_name: str = HYBRID_COLLECTION,
    ):
        self._qdrant = qdrant
        self._embed = embed_model
        self._reranker = reranker
        self._collection = collection_name

    @staticmethod
    def _build_filter(tenant_id: str, module: str | None = None, doc_type: str | None = None) -> models.Filter:
        """构建预过滤条件：tenant_id 与 status=online 是不可妥协的强制条件。"""
        must: list[models.Condition] = [
            models.FieldCondition(key="tenant_id", match=models.MatchValue(value=tenant_id)),
            models.FieldCondition(key="status", match=models.MatchValue(value="online")),
        ]
        if module:
            must.append(models.FieldCondition(key="module", match=models.MatchValue(value=module)))
        if doc_type:
            must.append(models.FieldCondition(key="doc_type", match=models.MatchValue(value=doc_type)))
        return models.Filter(must=must)

    def _recall_with_rrf(
        self,
        dense_vec: list[float],
        sparse_vec: models.SparseVector,
        q_filter: models.Filter,
        recall_k: int,
    ) -> list[models.ScoredPoint]:
        """利用 Qdrant Query API 一次请求完成：预过滤 + Dense/BM25 双路 Prefetch + 服务端 RRF 融合。"""
        prefetch = [
            models.Prefetch(query=dense_vec, using="dense", filter=q_filter, limit=recall_k),
        ]
        # 若用户提问全为停用词导致稀疏向量为空，则自动退化为仅 Dense 召回
        if sparse_vec.indices:
            prefetch.append(
                models.Prefetch(query=sparse_vec, using="bm25", filter=q_filter, limit=recall_k)
            )

        resp = self._qdrant.query_points(
            collection_name=self._collection,
            prefetch=prefetch,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=recall_k,
            with_payload=True,
        )
        return resp.points

    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        module: str | None = None,
        doc_type: str | None = None,
        recall_k: int = 20,
        top_n: int = 4,
        min_rerank_score: float = 0.30,
    ) -> list[SearchHit]:
        t0 = time.perf_counter()

        # 1. 编码查询向量（Dense + Sparse BM25）
        dense_vec = self._embed.encode([query], normalize_embeddings=True)[0].tolist()
        sparse_vec = encode_query_bm25(query)

        # 2. 第一步 + 第二步：带预过滤的双路召回与 RRF 融合
        strict_filter = self._build_filter(tenant_id=tenant_id, module=module, doc_type=doc_type)
        candidates = self._recall_with_rrf(dense_vec, sparse_vec, strict_filter, recall_k)

        # 零召回弹性降级：若 LLM 猜错了 module 导致 0 结果，放宽 module 重试（严禁放宽 tenant_id！）
        if not candidates and (module or doc_type):
            logger.info("Strict filter returned 0 hits (module=%s), relaxing to tenant-only filter", module)
            relaxed_filter = self._build_filter(tenant_id=tenant_id)
            candidates = self._recall_with_rrf(dense_vec, sparse_vec, relaxed_filter, recall_k)

        if not candidates:
            return []

        t_recall = (time.perf_counter() - t0) * 1000

        # 3. 第三步：Cross-Encoder Rerank 精排（针对子块打分，带异常熔断降级）
        child_texts = [pt.payload["text"] for pt in candidates]
        degraded = False
        try:
            # 注意：这里先取全量候选排序，便于后续父块去重后仍能凑够 top_n 个不同父块
            ranked_items = self._reranker.rerank(query, child_texts, top_n=len(child_texts))
        except Exception as exc:
            logger.warning("Reranker failed (%s), degrading to RRF ranking", exc)
            degraded = True
            ranked_items = None

        # 4. 父块去重 + 阈值截断 + Small-to-Big 还原父块
        hits: list[SearchHit] = []
        seen_parents: set[tuple[str, int]] = set()

        if not degraded and ranked_items is not None:
            for item in ranked_items:
                if item.score < min_rerank_score:
                    continue
                pl = candidates[item.index].payload
                parent_key = (pl["doc_id"], pl["parent_index"])
                if parent_key in seen_parents:
                    continue
                seen_parents.add(parent_key)
                hits.append(
                    SearchHit(
                        doc_id=pl["doc_id"],
                        title=pl["title"],
                        section=pl["section"],
                        module=pl.get("module", "general"),
                        score=round(item.score, 4),
                        child_text=pl["text"],
                        parent_text=pl["parent_text"],
                        degraded=False,
                    )
                )
                if len(hits) >= top_n:
                    break
        else:
            # 降级路径：直接使用 RRF 顺序（注意 RRF 分数约 0.01~0.03，不可套用 min_rerank_score）
            for pt in candidates:
                pl = pt.payload
                parent_key = (pl["doc_id"], pl["parent_index"])
                if parent_key in seen_parents:
                    continue
                seen_parents.add(parent_key)
                hits.append(
                    SearchHit(
                        doc_id=pl["doc_id"],
                        title=pl["title"],
                        section=pl["section"],
                        module=pl.get("module", "general"),
                        score=round(float(pt.score), 4),
                        child_text=pl["text"],
                        parent_text=pl["parent_text"],
                        degraded=True,
                    )
                )
                if len(hits) >= top_n:
                    break

        t_total = (time.perf_counter() - t0) * 1000
        logger.info(
            "hybrid_search query=%r tenant=%s candidates=%d hits=%d degraded=%s recall_ms=%.1f total_ms=%.1f",
            query, tenant_id, len(candidates), len(hits), degraded, t_recall, t_total,
        )
        return hits