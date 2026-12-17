"""Rerank 精排策略抽象：支持本地 CrossEncoder、标准 /v1/rerank HTTP API（SiliconFlow/Jina/Cohere）及故障降级。"""
from dataclasses import dataclass
import math
from typing import Protocol

import httpx
from sentence_transformers import CrossEncoder


@dataclass(frozen=True)
class RerankItem:
    index: int       # 对应输入 documents 列表的原始下标
    score: float     # 归一化到 [0, 1] 区间的相关性得分


class Reranker(Protocol):
    """等价于 Java 的 public interface Reranker"""
    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankItem]: ...


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


class LocalCrossEncoderReranker:
    """本地模型精排：适合本地开发或挂载了 GPU 的推理节点。注意必须单例持有！"""

    def __init__(self, model_name: str = "BAAI/bge-reranker-v2-m3", max_length: int = 1024):
        self._model = CrossEncoder(model_name, max_length=max_length)

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankItem]:
        if not documents:
            return []
        pairs = [(query, doc) for doc in documents]
        # bge-reranker 原始输出为 logits，通过 sigmoid 映射到 0~1 概率区间便于设定阈值
        raw_scores = self._model.predict(pairs, show_progress_bar=False)
        items = [RerankItem(index=i, score=_sigmoid(float(s))) for i, s in enumerate(raw_scores)]
        items.sort(key=lambda x: x.score, reverse=True)
        return items[:top_n]


class HttpApiReranker:
    """
    通用云端 / 内网推理服务精排（兼容 SiliconFlow 硅基流动 / Jina / Cohere / TEI）。
    示例（硅基流动）:
        base_url = "https://api.siliconflow.cn/v1/rerank"
        model    = "BAAI/bge-reranker-v2-m3"
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.siliconflow.cn/v1/rerank",
        model: str = "BAAI/bge-reranker-v2-m3",
        timeout_sec: float = 3.0,
    ):
        self._base_url = base_url
        self._model = model
        self._client = httpx.Client(
            timeout=timeout_sec,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankItem]:
        if not documents:
            return []
        resp = self._client.post(
            self._base_url,
            json={
                "model": self._model,
                "query": query,
                "documents": documents,
                "top_n": min(top_n, len(documents)),
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return [
            RerankItem(index=item["index"], score=float(item["relevance_score"]))
            for item in data["results"]
        ]


class NoopReranker:
    """透传降级实现：直接按 RRF 初筛顺序返回，用于压测对比或故障兜底。"""

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankItem]:
        return [
            RerankItem(index=i, score=1.0 / (i + 1))
            for i in range(min(top_n, len(documents)))
        ]