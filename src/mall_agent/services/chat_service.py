import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from mall_agent.agent.prompts import SYSTEM_PROMPT, build_runtime_block
from mall_agent.agent.tools import TOOL_SCHEMAS, ToolExecutor
from mall_agent.core.config import get_settings
from mall_agent.core.exceptions import AppError, ErrorCode
from mall_agent.infrastructure.db.models import ChatSession
from mall_agent.infrastructure.llm.client import LLMClient
from mall_agent.memory.context_trimmer import ContextTrimmer
from mall_agent.memory.message_protocol import ensure_tool_protocol, to_openai_message
from mall_agent.memory.token_counter import TokenCounter
from mall_agent.repositories.chat_repository import ChatRepository
from mall_agent.schemas.chat import SessionDetailData, SessionListData, SessionListItem

MAX_TOOL_ROUNDS_HINT = "工具调用次数超过上限，请稍后重试"


@dataclass(frozen=True)
class ChatResult:
    session_id: uuid.UUID
    reply: str
    summarized: bool
    dropped_turns: int
    context_tokens_est: int
    cached_tokens: int

def static_prefix_tokens(counter: TokenCounter) -> int:
    """静态前缀（System Prompt + 工具定义）的 Token 数。启动时计算一次。"""
    tools_json = json.dumps(TOOL_SCHEMAS, ensure_ascii=False, sort_keys=True)
    return counter.count_text(SYSTEM_PROMPT) + counter.count_text(tools_json)


def build_request_messages(summary: str | None, history: list[dict[str, Any]],
                           user_text: str) -> list[dict[str, Any]]:
    """组装请求消息。顺序即缓存策略：稳定内容在前，易变内容在后。"""
    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]  # ① 静态
    if summary:
        messages.append({"role": "system", "content": f"【历史摘要】\n{summary}"})  # ② 会话级稳定
    messages.extend(history)  # ③ 只追加
    messages.append({"role": "user", "content": user_text})  # ④ 本轮输入
    messages.append({"role": "system", "content": build_runtime_block()})  # ⑤ 动态，放最后
    return messages


class ChatService:
    def __init__(self, db: AsyncSession, repo: ChatRepository, trimmer: ContextTrimmer,
                 llm: LLMClient, tools: ToolExecutor, counter: TokenCounter) -> None:
        self._db = db
        self._repo = repo
        self._trimmer = trimmer
        self._llm = llm
        self._tools = tools
        self._cfg = get_settings()
        self._static_tokens = static_prefix_tokens(counter)

    async def create_session(self, user_id: int, title: str | None) -> uuid.UUID:
        async with self._db.begin():
            session = await self._repo.create_session(user_id, title)
            return session.id

    async def list_sessions(
        self,
        user_id: int,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> SessionListData:
        normalized_status = status.strip() if status and status.strip() else None
        offset = (page - 1) * page_size
        sessions, total = await self._repo.list_sessions_by_user(
            user_id, status=normalized_status, offset=offset, limit=page_size
        )
        return SessionListData(
            total=total,
            page=page,
            page_size=page_size,
            items=[
                SessionListItem(
                    session_id=s.id,
                    title=s.title,
                    channel=s.channel,
                    status=s.status,
                    summary_version=s.summary_version,
                    created_at=s.created_at,
                    updated_at=s.updated_at,
                )
                for s in sessions
            ],
        )

    async def get_session_detail(self, session_id: uuid.UUID, user_id: int) -> SessionDetailData:
        session = self._assert_owner(await self._repo.get_session(session_id), user_id)
        active = await self._repo.list_active_messages(session_id)
        return SessionDetailData(
            session_id=session_id,
            summary=session.summary,
            summary_version=session.summary_version,
            active_messages=len(active),
            active_tokens_est=sum(r.token_count for r in active),
            recent_messages=[
                {**to_openai_message(r), "created_at": r.created_at.isoformat()}
                for r in active
            ],
        )

    async def delete_session(self, session_id: uuid.UUID, user_id: int) -> None:
        async with self._db.begin():
            session = self._assert_owner(
                await self._repo.get_session_for_update(session_id), user_id
            )
            await self._repo.delete_session(session)

    async def chat(self, session_id: uuid.UUID, user_id: int, user_text: str) -> ChatResult:
        async with self._db.begin():  # 整个方法是一个事务：成功提交，异常回滚
            session = self._assert_owner(
                await self._repo.get_session_for_update(session_id), user_id)

            # 1) 读取历史并裁剪
            active_rows = await self._repo.list_active_messages(session_id)
            trim = await self._trimmer.build(session, active_rows, self._static_tokens)

            # 2) 组装请求，历史经过协议守护
            history = ensure_tool_protocol([to_openai_message(r) for r in trim.rows])
            messages = build_request_messages(trim.summary, history, user_text)

            # 3) Agent 循环
            new_msgs, reply, cached = await self._run_agent_loop(session_id, user_id, messages)

            # 4) 整轮新增消息一次性落库
            await self._repo.append_messages(
                session_id, [{"role": "user", "content": user_text}, *new_msgs])

        return ChatResult(
            session_id=session_id,
            reply=reply,
            summarized=trim.summarized,
            dropped_turns=trim.dropped_turns,
            context_tokens_est=trim.used_tokens,
            cached_tokens=cached,
        )

    async def _run_agent_loop(self, session_id: uuid.UUID, user_id: int,
                              messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str, int]:
        """返回 (本轮新增的 assistant/tool 消息, 最终回复, 缓存命中 Token 合计)。"""
        llm_cfg = self._cfg.llm
        new_msgs: list[dict[str, Any]] = []
        cached_total = 0
        for _ in range(self._cfg.agent.max_tool_rounds):
            result = await self._llm.chat(
                model=llm_cfg.chat_model,
                messages=messages,
                tools=TOOL_SCHEMAS,
                temperature=llm_cfg.chat_temperature)
            # 记录调用大模型的日志
            await self._repo.add_llm_call_log(session_id, "chat", result)
            #计算 缓存token
            cached_total += result.usage.cached_tokens

            msg = result.message
            messages.append(msg)
            new_msgs.append(msg)

            tool_calls = msg.get("tool_calls")
            if not tool_calls:  # 没有工具调用 = 最终回答
                return new_msgs, msg.get("content") or "", cached_total

            # 逐个执行工具，tool_call_id 必须与 tool_calls 一一对应
            for tc in tool_calls:
                output = await self._tools.execute(
                    user_id, tc["function"]["name"], tc["function"]["arguments"])
                tool_msg = {"role": "tool", "tool_call_id": tc["id"], "content": output}
                messages.append(tool_msg)
                new_msgs.append(tool_msg)

        # raise AppError(ErrorCode.TOOL_ROUNDS_EXCEEDED, MAX_TOOL_ROUNDS_HINT, http_status=500)

        # 达到 max_tool_rounds 上限时：不再传入 tools 参数，强制模型基于已搜集到的证据做最终回答
        fallback_prompt = {
            "role": "system",
            "content": "【步数限制提示】已达最大工具调用轮次，请勿再请求工具，直接严格依据上述已获取的工具结果回答；若尚未查到有效依据，请如实告知用户暂未查到。",
        }
        final_result = await self._llm.chat(
            model=llm_cfg.chat_model,
            messages=[*messages, fallback_prompt],
            tools=None,  # 关键：拔掉工具箱，保证 100% 收敛出文本回复
            temperature=llm_cfg.chat_temperature,
        )
        await self._repo.add_llm_call_log(session_id, "chat", final_result)
        cached_total += final_result.usage.cached_tokens
        final_msg = final_result.message
        new_msgs.append(final_msg)
        return new_msgs, final_msg.get("content") or "", cached_total




    @staticmethod
    def _assert_owner(session: ChatSession | None, user_id: int) -> ChatSession:
        """会话不存在和不属于当前用户，统一返回 404，不暴露会话是否存在。"""
        if session is None or session.user_id != user_id:
            raise AppError(ErrorCode.SESSION_NOT_FOUND, "会话不存在或不属于当前用户", http_status=404)
        return session
