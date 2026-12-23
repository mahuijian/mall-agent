import asyncio
import json
import logging
from typing import TypedDict, Annotated, Optional

from langchain_core.messages import BaseMessage, SystemMessage
from langgraph.config import get_stream_writer
from langgraph.constants import START, END
from langgraph.graph import add_messages, StateGraph
from pydantic import BaseModel, Field


logger = logging.getLogger(__name__)

def get_llm():
    from langchain_openai import ChatOpenAI

    from mall_agent.core.config import get_settings

    llm_cfg = get_settings().llm
    return ChatOpenAI(
        api_key=llm_cfg.api_key.get_secret_value(),
        model=llm_cfg.chat_model,
        base_url=llm_cfg.base_url or "https://api.deepseek.com",
        temperature=llm_cfg.chat_temperature,
        streaming=True,
    )

# =====================================================================
# 1. 定义图 State 与节点
# =====================================================================
class EcommerceAgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    order_id: Optional[str]
    order_snapshot: Optional[dict]
    refund_plan: Optional[dict]


async def classify_intent_node(state: EcommerceAgentState) -> dict:
    logger.info("开始意图识别节点， %s",json.dumps(state, ensure_ascii=False, default=str))
    writer = get_stream_writer()
    writer({"stage": "intent_recognition", "status": "running", "detail": "正在识别售后意图与提取订单号..."})

    logger.info("开始意图识别节点")
    llm = get_llm()
    # 这里故意调用一次 LLM！用来验证它的输出 Token 不会混入给前端的最终回复流里
    _ = await llm.ainvoke(
        [SystemMessage(content="提取JSON意图"), state["messages"][-1]]
    )

    user_text = str(state["messages"][-1].content)
    order_id = state.get("order_id") or "ORD-20261222"
    for word in user_text.replace("，", " ").split():
        if word.startswith("ORD-"):
            order_id = word.strip()

    return {"order_id": order_id}

async def query_order_node(state: EcommerceAgentState) -> dict:

    logger.info("查询订单节点 %s",json.dumps(state, ensure_ascii=False, default=str))
    writer = get_stream_writer()
    order_id = state["order_id"]

    logger.info("query_order_node，订单ID:%s", order_id)

    writer({"stage": "order_lookup", "status": "running", "detail": f"正在从订单中心拉取 {order_id} 履约快照..."})
    await asyncio.sleep(0.4)

    writer({"stage": "logistics_check", "status": "running", "detail": "正在校验顺丰冷链签收时间戳..."})
    await asyncio.sleep(0.3)

    return {
        "order_snapshot": {
            "order_id": order_id,
            "item": "智利 JJ 级车厘子 2.5kg",
            "paid": 198.0,
            "signed_hours_ago": 6,
        }
    }

async def match_policy_node(state: EcommerceAgentState) -> dict:

    logger.info("match_policy_node %s",json.dumps(state, ensure_ascii=False, default=str))

    writer = get_stream_writer()
    writer({"stage": "policy_matching", "status": "running", "detail": "正在匹配《生鲜类目坏单包赔细则 v2.4》..."})
    await asyncio.sleep(0.4)

    paid = (state.get("order_snapshot") or {}).get("paid", 198.0)
    return {
        "refund_plan": {
            "rule_code": "FRESH_24H_INSTANT_50",
            "eligible": True,
            "refund_amount": round(paid * 0.5, 2),
        }
    }

async def generate_reply_node(state: EcommerceAgentState) -> dict:

    logger.info("generate_reply_node %s",json.dumps(state, ensure_ascii=False, default=str))

    writer = get_stream_writer()
    writer({"stage": "reply_generation", "status": "running", "detail": "正在生成售后诊断与赔付方案..."})

    llm = get_llm()
    system_prompt = (
        f"你是电商金牌售后客服。当前订单快照：{state.get('order_snapshot')}，"
        f"系统核准赔付方案：{state.get('refund_plan')}。请礼貌、简洁地告知用户处理方案。"
    )
    # 在 LangGraph 节点内调用 ainvoke，开启 stream_mode="messages" 时底层会自动拦截并逐 Token 流式输出！
    ai_msg = await llm.ainvoke([SystemMessage(content=system_prompt), *state["messages"]])
    return {"messages": [ai_msg]}


def create_ecommerce_graph(checkpointer):
    workflow = StateGraph(EcommerceAgentState)
    workflow.add_node("classify_intent", classify_intent_node)
    workflow.add_node("query_order", query_order_node)
    workflow.add_node("match_policy", match_policy_node)
    workflow.add_node("generate_reply", generate_reply_node)

    workflow.add_edge(START, "classify_intent")
    workflow.add_edge("classify_intent", "query_order")
    workflow.add_edge("query_order", "match_policy")
    workflow.add_edge("match_policy", "generate_reply")
    workflow.add_edge("generate_reply", END)

    return workflow.compile(checkpointer=checkpointer)


# =====================================================================
# 3. 请求 DTO 与标准 SSE 格式化工具
# =====================================================================
class ChatStreamRequest(BaseModel):
    thread_id: str = Field(..., description="售后会话/工单ID，如 ticket_10086")
    message: str = Field(..., description="用户输入内容")

NODE_DISPLAY_NAMES = {
    "classify_intent": "售后意图解析完成",
    "query_order": "订单与冷链物流核验完成",
    "match_policy": "赔付规则计算完成",
    "generate_reply": "方案回复生成完毕",
}


