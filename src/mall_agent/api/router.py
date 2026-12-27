"""v1 版本路由聚合，便于将来增加 v2 而不影响 v1。"""
from fastapi import APIRouter

from mall_agent.api.v1.chat import router as chat_router
from mall_agent.api.v1.graph import router as graph_router
from mall_agent.api.v1.longgraph_chat import router as longgraph_chat
from mall_agent.api.v1.mcp import router as mcp_router
from mall_agent.api.v1.rag import router as rag_router
from mall_agent.api.v1.mall_graph import router as mall_graph_router

api_router = APIRouter()
api_router.include_router(chat_router)
api_router.include_router(rag_router)
api_router.include_router(longgraph_chat)
api_router.include_router(graph_router)
api_router.include_router(mcp_router)
api_router.include_router(mall_graph_router)

