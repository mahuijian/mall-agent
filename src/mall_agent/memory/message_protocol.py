"""OpenAI 消息协议工具：ORM 行 -> 协议 dict，以及 tool_calls 协议守护。

协议规则：assistant 带 tool_calls=[id1, id2] 时，后面必须紧跟对应的 tool 消息，
否则接口返回 400。这里是最后一道防线，历史数据损坏时也能修复后再发送。
"""
import json
from typing import Any

from mall_agent.infrastructure.db.models import ChatMessage


def to_openai_message(row: ChatMessage) -> dict[str, Any]:
    """数据库行 -> OpenAI messages 格式。tool_calls 与 tool_call_id 必须原样回放。"""
    msg: dict[str, Any] = {"role": row.role, "content": row.content}
    if row.tool_calls:
        msg["tool_calls"] = row.tool_calls
    if row.tool_call_id:
        msg["tool_call_id"] = row.tool_call_id
    if row.name:
        msg["name"] = row.name
    return msg


def ensure_tool_protocol(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fixed: list[dict[str, Any]] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg["role"] == "tool":        # 孤立的 tool 消息：前面没有对应的 tool_calls，丢弃
            i += 1
            continue

        fixed.append(msg)
        i += 1

        if msg["role"] == "assistant" and msg.get("tool_calls"):
            expected_ids = [tc["id"] for tc in msg["tool_calls"]]
            answered: dict[str, dict[str, Any]] = {}
            while i < len(messages) and messages[i]["role"] == "tool":
                answered[messages[i].get("tool_call_id")] = messages[i]
                i += 1
            # 按 tool_calls 的顺序补齐；缺失的用占位结果，保证协议合法
            for tc_id in expected_ids:
                fixed.append(answered.get(tc_id) or {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": json.dumps({"error": "工具调用未完成，请重试"}, ensure_ascii=False),
                })
    return fixed