"""Day 2 混合检索入库管线：Front Matter 元数据 + 父子块切分 + Dense(bge-m3) + Sparse(BM25)。"""
import hashlib
import uuid
from pathlib import Path

from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

from .bm25 import encode_doc_bm25
from .chunker import build_chunks
from .front_matter import parse_front_matter
from .ingest import MODEL_NAME, VECTOR_SIZE, extract_title, load_docs

HYBRID_COLLECTION = "agent_docs_hybrid_v2"
PIPELINE_VERSION = "hybrid-chunker-v2"  # 分词器或切分逻辑变更时递增此版本号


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
    for chunk, d_vec in zip(chunks, dense_vecs):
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