import operator
from typing import TypedDict, Annotated, Literal

from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages
from pydantic import BaseModel, Field


class Step(BaseModel):
    step_id: int = Field(description="步骤序号，从 1 开始递增")
    description: str = Field(description="当前步骤要完成的具体核查动作与预期使用的工具说明")
    is_final_report: bool = Field(
        default=False,
        description="该步骤是否为最终汇总撰写《线上支付掉单排障与处置报告》的步骤",
    )


class Plan(BaseModel):
    """Planner 节点结构化输出"""
    steps: list[Step] = Field(description="按顺序排列的结构化执行步骤列表（4~50 步）")


class StepRecord(TypedDict, total=False):
    """已归档步骤历史条目"""
    step_id: int
    description: str
    state: Literal["SUCCESS", "FAILED_INFRA", "DEGRADED_PASS"]
    result: str

class VerificationResult(BaseModel):
    """Verifier 节点 Rubric 审查结构化输出"""
    passed: bool = Field(description="是否通过质量审查（总分 >= 85 且无合规红线问题为 True）")
    score: int = Field(description="按 Rubric 量表打分 (0-100)")
    critique: str = Field(description="若未通过，给出具体可执行的修改指令；若通过则简述核查结论")


class ReplanDecision(BaseModel):
    """Replanner 节点动态重规划决策输出"""
    action: Literal["continue", "replace_plan", "finish"] = Field(
        description=(
            "continue: 当前步骤成功，按原定剩余计划继续下一步；"
            "replace_plan: 遇到下游数据源不可用故障或重大新发现，用 new_remaining_steps 替换剩余计划；"
            "finish: 所有排障核查与最终合规报告均已验收归档，结束整张图。"
        )
    )
    reasoning: str = Field(description="做出该路由决策的原因说明")
    new_remaining_steps: list[Step] = Field(
        default_factory=list,
        description="当 action='replace_plan' 时提供全新的后续步骤列表（最后一步必须设 is_final_report=True）",
    )
    final_output: str = Field(
        default="",
        description="当 action='finish' 时输出最终交付给用户的完整报告正文",
    )


class PlanExecuteState(TypedDict, total=False):
    task: str
    # 待执行的剩余步骤队列
    plan: list[Step]
    # # 已归档步骤轨迹（自动追加归约）
    past_steps: Annotated[list[StepRecord], operator.add]

    # 单步执行与 Verifier 内环自纠错上下文
    current_step: Step | None
    current_draft: str
    current_error_type: Literal["NONE", "QUALITY_DEFECT", "INFRA_ERROR"]
    critique_feedback: str
    revision_count: int
    max_revisions: int  # ⚠️ 工程底线：单步最大允许修正次数

    final_response: str
