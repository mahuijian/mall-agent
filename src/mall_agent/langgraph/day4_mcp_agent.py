# import asyncio
#
# from langchain_mcp_adapters.callbacks import Callbacks
# from langchain_mcp_adapters.client import MultiServerMCPClient
# from langchain_openai import ChatOpenAI
# from langgraph.constants import START
# from langgraph.graph import MessagesState, StateGraph
# from langgraph.prebuilt import ToolNode, tools_condition
# from mcp.types import ElicitResult
#
# from mall_agent.core.config import get_settings
#
# settings = get_settings()
#
# async def on_elicitation(mcp_context, params, context):
#     # 生产：把 params.message 推给前端审批（或接 Day 3 的 interrupt），这里演示直接同意
#     return ElicitResult(action="accept", content={"confirm": True, "approver_note": "客服主管已确认"})
#
# async def build_agent():
#     client = MultiServerMCPClient(
#         connections={
#             "mall-mcp-server": {
#                 "url": "http://127.0.0.1:8090/mcp",
#                 "transport": "streamable_http",
#             }
#         },
#         callbacks=Callbacks(on_elicitation=on_elicitation),
#     )
#     tools = await client.get_tools()
#
#     llm = ChatOpenAI(
#         api_key=settings.llm.api_key.get_secret_value(),
#         base_url=settings.llm.base_url or None,
#         timeout=settings.llm.timeout_seconds,
#         max_retries=settings.llm.max_retries,
#     )
#
#     async def agent(state: MessagesState):
#         return {"messages": [await llm.ainvoke(state["messages"])]}
#
#     g = StateGraph(MessagesState)
#     g.add_node("agent", agent)
#     g.add_node("tools", ToolNode(tools))
#     g.add_edge(START, "agent")
#     g.add_conditional_edges("agent", tools_condition)
#     g.add_edge("tools", "agent")
#     return g.compile()
#
#
# if __name__ == '__main__':
#     asyncio.run(build_agent())
#
