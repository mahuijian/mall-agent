"""文档入库管线：扫描目录 -> 切分 -> Embedding -> 幂等写入 Qdrant。"""
import argparse
import datetime as dt
import hashlib
import re
import uuid
from pathlib import Path

from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

from mall_agent.core.config import get_settings

try:
    from .chunker import build_chunks
except ImportError:
    from chunker import build_chunks

COLLECTION = "agent_docs_chunks_v1"
MODEL_NAME = "BAAI/bge-m3"    # 1024 维，8192 token，MIT
VECTOR_SIZE = 1024
CHUNK_VERSION = "chunker-v1"  # 切分算法变了就改这里，触发重新入库

# 默认文档目录：改成你自己的 Markdown 目录即可
DEFAULT_DOCS_DIR = Path(__file__).resolve().parents[3] / "corpus"


# ---------- 1. 读取文档 ----------

def extract_title(text: str, fallback: str) -> str:
    m = re.search(r"^#\s+(.+)$", text, re.M)
    return m.group(1).strip() if m else fallback


def load_docs(root: Path):
    for p in sorted(root.rglob("*.md")):
        text = p.read_text(encoding="utf-8", errors="ignore")
        yield {
            "doc_id": p.relative_to(root).as_posix(),   # 稳定的文档主键
            "source": str(p.resolve()),                 # 生产中应换成 URL 或 git 路径
            "title": extract_title(text, p.stem),
            "updated_at": dt.datetime.fromtimestamp(
                p.stat().st_mtime, dt.timezone.utc).isoformat(),
            "text": text,
        }


# ---------- 2. Qdrant 辅助 ----------

def tenant_cond(tenant: str) -> models.FieldCondition:
    return models.FieldCondition(key="tenant_id", match=models.MatchValue(value=tenant))


def doc_conds(tenant: str, doc_id: str) -> list[models.FieldCondition]:
    return [tenant_cond(tenant),
            models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))]


def ensure_collection(client: QdrantClient):
    if client.collection_exists(COLLECTION):
        return
    client.create_collection(
        collection_name=COLLECTION,
        vectors_config=models.VectorParams(size=VECTOR_SIZE, distance=models.Distance.COSINE),
    )
    # 过滤字段建索引，否则按 tenant/doc 过滤会退化为全表扫描
    for field, schema in [
        ("tenant_id", models.PayloadSchemaType.KEYWORD),
        ("doc_id", models.PayloadSchemaType.KEYWORD),
        ("chunk_index", models.PayloadSchemaType.INTEGER),
    ]:
        client.create_payload_index(collection_name=COLLECTION,
                                    field_name=field, field_schema=schema)


def make_point_id(tenant: str, doc_id: str, chunk_index: int) -> str:
    # 确定性 ID：同一个块永远是同一个 ID，重复写入即覆盖
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant}|{doc_id}|{chunk_index}"))


def existing_hash(client: QdrantClient, tenant: str, doc_id: str) -> str | None:
    pts, _ = client.scroll(
        collection_name=COLLECTION,
        scroll_filter=models.Filter(must=doc_conds(tenant, doc_id)),
        limit=1, with_payload=["content_hash"], with_vectors=False,
    )
    return pts[0].payload["content_hash"] if pts else None


# ---------- 3. 单篇入库（幂等） ----------

def ingest_doc(client: QdrantClient, model: SentenceTransformer,
               doc: dict, tenant: str, force: bool = False) -> str:
    h = hashlib.sha256((CHUNK_VERSION + doc["text"]).encode("utf-8")).hexdigest()
    if not force and existing_hash(client, tenant, doc["doc_id"]) == h:
        return "skip (unchanged)"

    chunks = build_chunks(doc["text"], doc["title"])
    if not chunks:
        return "skip (empty)"

    vectors = model.encode([c.text for c in chunks], batch_size=16,
                           normalize_embeddings=True, show_progress_bar=False)

    points = [
        models.PointStruct(
            id=make_point_id(tenant, doc["doc_id"], c.chunk_index),
            vector=v.tolist(),
            payload={
                "tenant_id": tenant,
                "doc_id": doc["doc_id"],
                "source": doc["source"],
                "title": doc["title"],
                "section": c.section,
                "updated_at": doc["updated_at"],
                "content_hash": h,
                "chunk_index": c.chunk_index,
                "parent_index": c.parent_index,
                "text": c.text,
                "parent_text": c.parent_text,
            },
        )
        for c, v in zip(chunks, vectors)
    ]
    client.upsert(collection_name=COLLECTION, points=points, wait=True)

    # 先写后删：清理旧版本中多出来的块（新版本块数变少时）
    client.delete(
        collection_name=COLLECTION,
        points_selector=models.FilterSelector(filter=models.Filter(must=doc_conds(
            tenant, doc["doc_id"]) + [models.FieldCondition(
            key="chunk_index", range=models.Range(gte=len(chunks)))])),
        wait=True,
    )
    return f"ok ({len(chunks)} chunks)"


def prune(client: QdrantClient, tenant: str, live_ids: set[str]):
    """删除 Qdrant 中存在、但目录里已经不存在的文档。"""
    stored: set[str] = set()
    offset = None
    while True:
        pts, offset = client.scroll(
            collection_name=COLLECTION,
            scroll_filter=models.Filter(must=[tenant_cond(tenant)]),
            limit=256, offset=offset, with_payload=["doc_id"], with_vectors=False,
        )
        stored.update(p.payload["doc_id"] for p in pts)
        if offset is None:
            break
    for doc_id in stored - live_ids:
        client.delete(collection_name=COLLECTION, points_selector=models.FilterSelector(
            filter=models.Filter(must=doc_conds(tenant, doc_id))))
        print(f"pruned: {doc_id}")


# ---------- 4. CLI 入口 ----------

def main():
    settings = get_settings()
    ap = argparse.ArgumentParser(description="文档入库管线")
    ap.add_argument("--docs", default=str(DEFAULT_DOCS_DIR),
                    help="Markdown 目录；不传时默认使用 DEFAULT_DOCS_DIR")
    ap.add_argument("--tenant", default=settings.rag.tenant, help="租户 ID")
    ap.add_argument("--url", default=settings.rag.qdrant_url, help="Qdrant 服务地址")
    ap.add_argument("--local", default=None, help="改用本地持久化目录，如 ./qdrant_local")
    ap.add_argument("--force", action="store_true", help="忽略 content_hash，强制重新入库")
    ap.add_argument("--prune", action="store_true", help="删除目录中已不存在的文档")
    args = ap.parse_args()

    docs_dir = DEFAULT_DOCS_DIR.resolve()
    if not docs_dir.is_dir():
        ap.error(f"文档目录不存在: {docs_dir}（相对路径基于当前工作目录，请检查 Working directory 或使用绝对路径）")

    docs = list(load_docs(docs_dir))
    print(f"docs dir: {docs_dir}")
    print(f"found 文件 {len(docs)} docs")
    if not docs:
        print("warning: 目录中没有找到 .md 文件")

    client = QdrantClient(path=args.local) if args.local else QdrantClient(url=args.url)
    ensure_collection(client)

    model = SentenceTransformer(MODEL_NAME)
    assert model.get_embedding_dimension() == VECTOR_SIZE, "向量维度与 collection 不一致"

    for d in docs:
        status = ingest_doc(client, model, d, args.tenant, args.force)
        print(f"{d['doc_id']:60s} {status}")

    if args.prune:
        prune(client, args.tenant, {d["doc_id"] for d in docs})


if __name__ == "__main__":
    main()