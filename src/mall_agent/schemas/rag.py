"""RAG 知识库入库与检索请求/响应 DTO。"""
from pydantic import BaseModel, ConfigDict, Field


class HybridIngestRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    tenant: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="租户 ID，不传则使用配置项 RAG__TENANT",
    )


class HybridIngestDocResult(BaseModel):
    doc_id: str
    status: str


class HybridIngestData(BaseModel):
    tenant: str
    collection: str
    docs_dir: str
    total_docs: int
    results: list[HybridIngestDocResult]
