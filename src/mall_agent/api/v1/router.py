# src/mall_agent/api/v1/router.py
"""v1 版本路由聚合，便于将来增加 v2 而不影响 v1。"""
from fastapi import APIRouter

from mall_agent.api.v1.chat import router as chat_router

api_router = APIRouter()
api_router.include_router(chat_router)
