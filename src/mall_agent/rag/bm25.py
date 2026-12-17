"""BM25 稀疏向量编码器（适配 Qdrant SparseVector + Modifier.IDF）。"""
import hashlib
from collections import Counter
from qdrant_client import models

try:
    from .tokenizer import tokenize
except ImportError:
    from tokenizer import tokenize

K1 = 1.2
B = 0.75
AVG_DOC_LEN = 65.0  # 子块（≤600字符）分词后的经验平均词数


def term_to_id(term: str) -> int:
    """确定性词项哈希：将任意词映射为 31-bit 正整数下标，跨进程/跨机器严格一致。"""
    digest = hashlib.blake2b(term.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, byteorder="big") & 0x7FFFFFFF


def encode_doc_bm25(text: str, k1: float = K1, b: float = B, avgdl: float = AVG_DOC_LEN) -> models.SparseVector:
    """文档入库侧编码：计算 TF 饱和与文档长度归一化权重。"""
    tokens = tokenize(text)
    if not tokens:
        return models.SparseVector(indices=[], values=[])

    doc_len = len(tokens)
    tf_counter = Counter(tokens)

    # 注意：极小概率哈希碰撞时累加权重，保证 indices 严格唯一（Qdrant 要求）
    weights_by_id: dict[int, float] = {}
    norm_denom_part = k1 * (1.0 - b + b * (doc_len / avgdl))

    for term, tf in tf_counter.items():
        tid = term_to_id(term)
        weight = (tf * (k1 + 1.0)) / (tf + norm_denom_part)
        weights_by_id[tid] = weights_by_id.get(tid, 0.0) + float(weight)

    indices = list(weights_by_id.keys())
    values = [weights_by_id[i] for i in indices]
    return models.SparseVector(indices=indices, values=values)


def encode_query_bm25(query: str) -> models.SparseVector:
    """查询侧编码：去重后每个查询词权重为 1.0，IDF 由 Qdrant 服务端自动相乘。"""
    tokens = tokenize(query)
    if not tokens:
        return models.SparseVector(indices=[], values=[])

    unique_ids = sorted({term_to_id(t) for t in tokens})
    return models.SparseVector(
        indices=unique_ids,
        values=[1.0] * len(unique_ids),
    )