from datetime import datetime, UTC
from typing import Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")

# ==================== 1. Store 落库存储结构（Value JSON） ====================

class SemanticFactRecord(BaseModel):
    """🔵 语义记忆：用户职责、个人偏好、环境拓扑事实（按 slot_key 唯一覆写）。"""
    slot_key: str = Field(
        description="规范化唯一槽位键，格式 <domain>:<name>，如 profile:responsible_team, pref:response_style"
    )
    fact: str = Field(description="当前最新有效事实陈述，简洁明确，不超过 120 字")
    previous_fact: str | None = Field(default=None, description="被本次覆写的旧事实（用于审计溯源）")
    source_thread_id: str = Field(description="最后一次更新该事实的会话 thread_id")
    updated_at: str = Field(default_factory=utc_now_iso)
    # ★ BaseStore 向量索引专用字段：只对 search_text 做 Embedding，避免时间戳干扰向量语义
    search_text: str = Field(description="用于向量检索的文本，格式：'{slot_key}: {fact}'")


class EpisodicCaseRecord(BaseModel):
    """🟣 情景记忆：成功解决或人工审批通过的历史故障排障经验（动态 Few-Shot）。"""
    case_id: str = Field(description="案例唯一键，如 case:ERR_PAY_4002:NO202612310088")
    error_code: str | None = Field(default=None, description="关联错误码，如 ERR_PAY_4002")
    symptom: str = Field(description="故障症状：用户怎么描述的、订单与网关分别是什么表象")
    root_cause: str = Field(description="定位到的真实根因")
    resolution_path: str = Field(description="验证成功的标准解决步骤与调用的工具链")
    verified: bool = Field(default=True, description="是否经过工具双源核验或人工审批确认")
    source_thread_id: str
    created_at: str = Field(default_factory=utc_now_iso)
    search_text: str = Field(description="用于向量相似度召回的症状+错误码组合文本")


class ProceduralRuleRecord(BaseModel):
    """🔴 程序记忆：护栏拦截或人工驳回沉淀的高频防踩坑红线。"""
    rule_key: str = Field(description="规则唯一键，如 rule:ops_sql_must_limit")
    trigger_scene: str = Field(description="触发该红线的业务场景")
    redline_rule: str = Field(description="必须遵守的强制修正动作")
    hit_count: int = Field(default=1, ge=1, description="累计踩坑/触发次数，越高优先级越靠前")
    updated_at: str = Field(default_factory=utc_now_iso)
    search_text: str

# ==================== 2. 后台 LLM Consolidator 结构化输出契约 ====================

class SemanticPatchOp(BaseModel):
    """单条语义记忆的冲突合并指令。"""
    action: Literal["upsert", "delete"] = Field(
        description="upsert=新增或覆盖同槽位旧事实；delete=用户明确取消该偏好/职责已失效"
    )
    slot_key: str = Field(
        description="必须优先复用已有槽位列表中的 slot_key！仅当属于全新维度时才按 <domain>:<snake_case> 新建"
    )
    fact: str = Field(default="", description="upsert 时必填：合并后的最新单一事实，严禁保留已过时的旧职责")
    reason: str = Field(default="", description="简述为什么新增、覆写或删除（不超过40字）")

class EpisodicCandidate(BaseModel):
    """本轮若成功闭环了一起典型排障工单，提炼一条情景经验。"""
    error_code: str | None = None
    symptom: str
    root_cause: str
    resolution_path: str


class ProceduralCandidate(BaseModel):
    """本轮若发生护栏打回或人工审批驳回，提炼一条程序红线。"""
    rule_key: str = Field(description="规范化规则键，如 rule:ops_sql_must_limit")
    trigger_scene: str
    redline_rule: str


class MemoryConsolidationOutput(BaseModel):
    """后台异步提取 LLM 一次性输出的完整增量包。"""
    semantic_patches: list[SemanticPatchOp] = Field(default_factory=list)
    episodic_case: EpisodicCandidate | None = Field(
        default=None,
        description="仅当本轮完成了真实故障定位与解决闭环时才填写，普通问答填 null",
    )
    procedural_rule: ProceduralCandidate | None = Field(
        default=None,
        description="仅当本轮出现了 [护栏拦截] 或 [人工驳回] 教训时才填写，否则填 null",
    )