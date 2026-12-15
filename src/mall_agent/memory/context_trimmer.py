"""上下文裁剪器：超阈值滚动摘要 + 滑动窗口。

核心原则：
1. 切分单位是"用户轮次"（Unit），整轮保留或整轮丢弃，tool_calls 与 tool 不会被拆散。
2. 先摘要后窗口：旧轮次压缩成摘要归档，仍超预算再由窗口裁掉更旧的轮次。
3. 摘要失败不影响主流程，降级为纯滑动窗口。
"""
import logging
from dataclasses import dataclass, field

from mall_agent.agent.prompts import SUMMARY_SYSTEM_PROMPT
from mall_agent.core.config import get_settings
from mall_agent.infrastructure.db.models import ChatMessage, ChatSession
from mall_agent.infrastructure.llm.client import LLMClient, LLMResult
from mall_agent.memory.token_counter import TokenCounter
from mall_agent.repositories.chat_repository import ChatRepository

logger = logging.getLogger(__name__)


@dataclass
class Unit:
    """一个完整的用户轮次。"""
    rows: list[ChatMessage] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return sum(r.token_count for r in self.rows)


@dataclass(frozen=True)
class TrimResult:
    summary: str | None        # 当前有效的历史摘要
    rows: list[ChatMessage]    # 保留下来的原始消息
    summarized: bool           # 本次是否触发了压缩
    dropped_turns: int         # 本次被窗口丢弃的轮数
    used_tokens: int           # 估算的上下文占用


def group_into_units(rows: list[ChatMessage]) -> list[Unit]:
    """遇到 user 开启新 Unit，assistant 与 tool 归入当前 Unit。"""
    units: list[Unit] = []
    for row in rows:
        if row.role == "user" or not units:
            units.append(Unit(rows=[row]))
        else:
            units[-1].rows.append(row)
    return units


def fit_window(units: list[Unit], budget: int, max_turns: int,
               low_watermark: float) -> list[Unit]:
    """滑动窗口：从最新轮次往前装，直到预算用完。

    水位线：一旦超预算，就一次裁到 budget * low_watermark。
    原因：每轮只删一点，前缀每轮都变，缓存无法命中；一次裁到 70%，之后几轮前缀保持稳定。
    """
    candidates = units[-max_turns:]
    total = sum(u.tokens for u in candidates)
    limit = budget if total <= budget else int(budget * low_watermark)

    kept: list[Unit] = []
    used = 0
    for unit in reversed(candidates):
        if kept and used + unit.tokens > limit:   # 至少保留最新一轮
            break
        kept.insert(0, unit)
        used += unit.tokens
    return kept


def render_transcript(rows: list[ChatMessage]) -> str:
    """把消息转为纯文本对话稿，供摘要模型阅读。工具结果截断，控制摘要输入长度。"""
    lines: list[str] = []
    for r in rows:
        if r.role == "user":
            lines.append(f"用户: {r.content}")
        elif r.role == "assistant":
            if r.tool_calls:
                names = ", ".join(tc["function"]["name"] for tc in r.tool_calls)
                lines.append(f"客服调用工具: {names}")
            if r.content:
                lines.append(f"客服: {r.content}")
        elif r.role == "tool":
            lines.append(f"工具结果: {(r.content or '')[:300]}")
    return "\n".join(lines)


class ContextTrimmer:
    def __init__(self, counter: TokenCounter, llm: LLMClient, repo: ChatRepository) -> None:
        self._counter = counter
        self._llm = llm
        self._repo = repo
        self._cfg = get_settings()

    async def build(self, session: ChatSession, active_rows: list[ChatMessage],
                    static_tokens: int) -> TrimResult:
        """static_tokens：System Prompt 与工具定义的 Token 数，不参与裁剪，但占用预算。"""
        ctx = self._cfg.context
        units = group_into_units(active_rows)
        summary = session.summary
        summarized = False

        # ---------- 第 1 步：超阈值则滚动摘要 ----------
        # 阈值只统计"历史"，不含静态前缀。否则静态部分本身超过阈值，每轮都会摘要。
        history_tokens = sum(u.tokens for u in units) + self._counter.count_text(summary)
        if history_tokens > ctx.summary_trigger_tokens and len(units) > ctx.keep_recent_turns:
            cut = len(units) - ctx.keep_recent_turns
            older, units = units[:cut], units[cut:]          # 旧轮次压缩，新轮次保留原文
            older_rows = [r for u in older for r in u.rows]
            try:
                new_summary = await self._summarize(session, summary, older_rows)
            except Exception:
                logger.exception("滚动摘要失败，降级为仅滑动窗口")
                units = older + units                        # 恢复旧轮次
            else:
                # 归档旧消息与更新摘要在同一事务中完成（调用方的事务）
                await self._repo.archive_and_update_summary(
                    session, [r.id for r in older_rows], new_summary)
                summary = new_summary
                summarized = True

        # ---------- 第 2 步：滑动窗口 ----------
        summary_tokens = self._counter.count_text(summary)
        budget = ctx.max_tokens - static_tokens - summary_tokens
        kept = fit_window(units, budget, ctx.max_window_turns, ctx.trim_low_watermark)

        return TrimResult(
            summary=summary,
            rows=[r for u in kept for r in u.rows],
            summarized=summarized,
            dropped_turns=len(units) - len(kept),
            used_tokens=static_tokens + summary_tokens + sum(u.tokens for u in kept),
        )

    async def _summarize(self, session: ChatSession, prev_summary: str | None,
                         rows: list[ChatMessage]) -> str:
        """用轻量模型把"已有摘要 + 新增对话"合并成新摘要。temperature=0 保证稳定。"""
        llm_cfg = self._cfg.llm
        messages = [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content":
                f"【已有摘要】\n{prev_summary or '（无）'}\n\n【新增对话】\n{render_transcript(rows)}"},
        ]
        result: LLMResult = await self._llm.chat(
            model=llm_cfg.summary_model,
            messages=messages,
            temperature=llm_cfg.summary_temperature)
        await self._repo.add_llm_call_log(session.id, "summary", result)
        return (result.message.get("content") or "").strip()