from collections.abc import Sequence
from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.messages import AnyMessage
from langchain_core.tools import BaseTool
from langgraph.graph import add_messages

from mall_agent.multi_agent.evidence_store import EvidenceStore
from mall_agent.multi_agent.prompts import KNOWLEDGE_PROMPT
from mall_agent.multi_agent.react_subagent import build_react_subagent, merge_active_skills
from mall_agent.skills.dynamic_tool_router import DynamicToolRouter
from mall_agent.skills.skill_registry import SkillRegistry


class KnowledgeInput(TypedDict):
    task: str
    error_code: NotRequired[str | None]


class KnowledgeOutput(TypedDict):
    report: dict[str, Any]


class KnowledgeAgent(TypedDict, total=False):
    task: str
    error_code: str | None
    messages: Annotated[list[AnyMessage], add_messages]
    active_skills: Annotated[list[str], merge_active_skills]
    tool_rounds: int
    report: dict[str, Any]


def build_knowledge_agent(
        llm: Any,
        evidence_store: EvidenceStore,
        *,
        tools: Sequence[BaseTool] = (),
        skill_registry: SkillRegistry | None = None,
        tool_router: DynamicToolRouter | None = None,
):
    def render_task(state: dict[str, Any]) -> str:
        return f"{state['task']}\n相关错误码：{state.get('error_code') or '无'}"

    return build_react_subagent(
        name="knowledge_agent",
        state_schema=KnowledgeAgent,
        input_schema=KnowledgeInput,
        output_schema=KnowledgeOutput,
        llm=llm,
        tools=tools,
        skill_registry=skill_registry,
        tool_router=tool_router,
        system_prompt=KNOWLEDGE_PROMPT,
        evidence_store=evidence_store,
        render_task=render_task,
        max_tool_rounds=3,
    )
