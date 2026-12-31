from typing import Literal

from pydantic import BaseModel, Field

REPORT_MAX_CHARS = 300
MAX_KEY_FACTS = 8


class SubAgentReport(BaseModel):
    agent: str = Field(default="", description="由系统填充，模型无需填写")
    status: Literal["success", "partial", "failed"] = Field(
        default="partial",
        description="success=任务完成；partial=部分信息缺失；failed=无法完成",
    )
    conclusion: str = Field(
        description=f"给调度主管看的结论，不超过 {REPORT_MAX_CHARS} 字。严禁粘贴原始日志、SQL 结果集、JSON 报文"
    )
    key_facts: list[str] = Field(
        default_factory=list,
        description=f"关键事实，形如 order_status=PENDING_PAYMENT，最多 {MAX_KEY_FACTS} 条",
    )
    evidence_refs: list[str] = Field(default_factory=list, description="由系统填充：原始证据引用 ID")
    suggested_next: str | None = Field(default=None, description="建议主管下一步做什么，没有则为空")

    def clipped(self) -> "SubAgentReport":
        """硬截断兜底：模型偶尔不听话写超长，用代码强制保证契约。"""
        return self.model_copy(update={
            "conclusion": self.conclusion[:REPORT_MAX_CHARS],
            "key_facts": [f[:80] for f in self.key_facts[:MAX_KEY_FACTS]],
        })

    def render(self) -> str:
        """渲染成主管 Prompt 里的一小段文本。"""
        facts = "；".join(self.key_facts) or "无"
        return (
            f"[{self.agent} | {self.status}] {self.conclusion}\n"
            f"    关键事实：{facts}\n"
            f"    建议下一步：{self.suggested_next or '无'}"
        )
