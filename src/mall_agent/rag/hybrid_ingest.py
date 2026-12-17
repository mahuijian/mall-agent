"""Day 2 混合检索入库管线：Front Matter 元数据 + 父子块切分 + Dense(bge-m3) + Sparse(BM25)。"""
import hashlib
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

from mall_agent.core.config import get_settings

try:
    from .bm25 import encode_doc_bm25
    from .chunker import build_chunks
    from .front_matter import parse_front_matter
    from .ingest import MODEL_NAME, VECTOR_SIZE, extract_title, load_docs
except ImportError:
    from bm25 import encode_doc_bm25
    from chunker import build_chunks
    from front_matter import parse_front_matter
    from ingest import MODEL_NAME, VECTOR_SIZE, extract_title, load_docs

HYBRID_COLLECTION = "agent_docs_hybrid_v2"
PIPELINE_VERSION = "hybrid-chunker-v2"  # 分词器或切分逻辑变更时递增此版本号

# ---------- 可执行入口配置：租户与 Qdrant 地址读取 .env ----------
DEFAULT_DOCS_DIR = Path(__file__).resolve().parents[3] / "corpus"
LOCAL_PATH: str | None = None   # 设为本地持久化目录时优先使用本地 Qdrant


def ensure_hybrid_collection(client: QdrantClient) -> None:
    if client.collection_exists(HYBRID_COLLECTION):
        return

    client.create_collection(
        collection_name=HYBRID_COLLECTION,
        # 稠密命名向量
        vectors_config={
            "dense": models.VectorParams(size=VECTOR_SIZE, distance=models.Distance.COSINE),
        },
        # 稀疏命名向量：开启服务端实时 IDF 计算
        sparse_vectors_config={
            "bm25": models.SparseVectorParams(modifier=models.Modifier.IDF),
        },
    )

    # 所有预过滤字段必须建 Payload 索引！
    indexed_fields = [
        ("tenant_id", models.PayloadSchemaType.KEYWORD),
        ("doc_id", models.PayloadSchemaType.KEYWORD),
        ("module", models.PayloadSchemaType.KEYWORD),
        ("doc_type", models.PayloadSchemaType.KEYWORD),
        ("status", models.PayloadSchemaType.KEYWORD),
        ("chunk_index", models.PayloadSchemaType.INTEGER),
    ]
    for field_name, schema_type in indexed_fields:
        client.create_payload_index(
            collection_name=HYBRID_COLLECTION,
            field_name=field_name,
            field_schema=schema_type,
        )


def make_point_id(tenant: str, doc_id: str, chunk_index: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant}|{doc_id}|{chunk_index}"))


def ingest_hybrid_doc(
    client: QdrantClient,
    embed_model: SentenceTransformer,
    raw_doc: dict,
    tenant: str,
) -> str:
    meta, clean_markdown = parse_front_matter(raw_doc["text"])
    title = extract_title(clean_markdown, Path(raw_doc["doc_id"]).stem)
    content_hash = hashlib.sha256((PIPELINE_VERSION + raw_doc["text"]).encode("utf-8")).hexdigest()

    chunks = build_chunks(clean_markdown, title)
    if not chunks:
        return "skip (empty)"

    # 1. 批量生成 Dense 稠密向量
    dense_vecs = embed_model.encode(
        [c.text for c in chunks],
        batch_size=16,
        normalize_embeddings=True,
        show_progress_bar=False,
    )

    # 2. 逐块编码 BM25 稀疏向量并组装多向量 PointStruct
    points: list[models.PointStruct] = []
    for chunk, d_vec in zip(chunks, dense_vecs, strict=True):
        s_vec = encode_doc_bm25(chunk.text)
        points.append(
            models.PointStruct(
                id=make_point_id(tenant, raw_doc["doc_id"], chunk.chunk_index),
                vector={
                    "dense": d_vec.tolist(),
                    "bm25": s_vec,
                },
                payload={
                    "tenant_id": tenant,
                    "doc_id": raw_doc["doc_id"],
                    "source": raw_doc["source"],
                    "title": title,
                    "section": chunk.section,
                    "module": meta.get("module", "general"),
                    "doc_type": meta.get("doc_type", "policy"),
                    "status": meta.get("status", "online"),
                    "updated_at": raw_doc["updated_at"],
                    "content_hash": content_hash,
                    "chunk_index": chunk.chunk_index,
                    "parent_index": chunk.parent_index,
                    "text": chunk.text,
                    "parent_text": chunk.parent_text,
                },
            )
        )

    client.upsert(collection_name=HYBRID_COLLECTION, points=points, wait=True)
    return f"ok ({len(chunks)} hybrid chunks)"


@dataclass
class DocIngestResult:
    doc_id: str
    status: str


@dataclass
class HybridIngestSummary:
    tenant: str
    collection: str
    docs_dir: str
    total_docs: int
    results: list[DocIngestResult]


@lru_cache(maxsize=1)
def get_embed_model() -> SentenceTransformer:
    model = SentenceTransformer(MODEL_NAME)
    assert model.get_embedding_dimension() == VECTOR_SIZE, "向量维度与 collection 不一致"
    return model


def run_hybrid_ingest(
    *,
    tenant: str | None = None,
    docs_dir: Path | None = None,
    qdrant_url: str | None = None,
) -> HybridIngestSummary:
    settings = get_settings()
    resolved_tenant = tenant or settings.rag.tenant
    resolved_qdrant_url = qdrant_url or settings.rag.qdrant_url
    resolved_docs_dir = (docs_dir or DEFAULT_DOCS_DIR).resolve()

    if not resolved_docs_dir.is_dir():
        raise FileNotFoundError(f"文档目录不存在: {resolved_docs_dir}")

    docs = list(load_docs(resolved_docs_dir))
    if not docs:
        return HybridIngestSummary(
            tenant=resolved_tenant,
            collection=HYBRID_COLLECTION,
            docs_dir=str(resolved_docs_dir),
            total_docs=0,
            results=[],
        )

    client = QdrantClient(path=LOCAL_PATH) if LOCAL_PATH else QdrantClient(url=resolved_qdrant_url)
    try:
        ensure_hybrid_collection(client)
        model = get_embed_model()

        results: list[DocIngestResult] = []
        for doc in docs:
            status = ingest_hybrid_doc(client, model, doc, resolved_tenant)
            results.append(DocIngestResult(doc_id=doc["doc_id"], status=status))

        return HybridIngestSummary(
            tenant=resolved_tenant,
            collection=HYBRID_COLLECTION,
            docs_dir=str(resolved_docs_dir),
            total_docs=len(docs),
            results=results,
        )
    finally:
        client.close()

