"""RAG 知识库入库与检索请求/响应 DTO。"""
from dataclasses import dataclass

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

class RagChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)
    # 简化演示：实际生产可像 ChatService 一样根据 session_id 从 PostgreSQL 读取裁剪后的历史
    history: list[dict[str, str]] = Field(default_factory=list)
    summary: str | None = None
    module: str | None = None


@dataclass(frozen=True)
class Citation:
    """发给前端用于点击 [1][2] 反查原文段落的溯源数据。"""
    ref_id: int        # 对应正文中的 [1], [2]
    doc_id: str        # 原文档文件名，如 "refunds.md"
    title: str         # 文档标题
    section: str       # 章节面包屑
    score: float       # Rerank 分数
    snippet: str       # 命中的子块（用于前端高亮定位）
    parent_text: str   # 完整父块（用于前端展开阅读全文）