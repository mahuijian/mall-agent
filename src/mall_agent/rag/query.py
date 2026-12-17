"""检索验证：子块召回 -> 返回父块（Small-to-Big）。"""
import argparse

from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

from mall_agent.core.config import get_settings

try:
    from .ingest import COLLECTION, MODEL_NAME, tenant_cond
except ImportError:
    from ingest import COLLECTION, MODEL_NAME, tenant_cond


def search(client: QdrantClient, model: SentenceTransformer,
           question: str, tenant: str, k: int = 5):
    qvec = model.encode([question], normalize_embeddings=True)[0].tolist()
    resp = client.query_points(
        collection_name=COLLECTION,
        query=qvec,
        query_filter=models.Filter(must=[tenant_cond(tenant)]),  # 多租户：必须过滤
        limit=k,
        with_payload=True,
    )
    return resp.points


def main():
    settings = get_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="123 订单状态是什么")
    ap.add_argument("--tenant", default=settings.rag.tenant)
    ap.add_argument("--url", default=settings.rag.qdrant_url)
    ap.add_argument("--local", default=None)
    args = ap.parse_args()

    client = QdrantClient(path=args.local) if args.local else QdrantClient(url=args.url)
    model = SentenceTransformer(MODEL_NAME)

    for i, p in enumerate(search(client, model, args.query, args.tenant), 1):
        pl = p.payload
        print(f"\n#{i} score={p.score:.3f} | {pl['section']}")
        print(f"   source: {pl['source']}")
        print(f"   child : {pl['text'][:120].replace(chr(10), ' ')}...")
        print(f"   parent(给LLM的完整上下文): {len(pl['parent_text'])} chars")


if __name__ == "__main__":
    main()