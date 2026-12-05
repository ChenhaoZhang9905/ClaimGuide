# backend/api/router.py
# API 路由总入口

from fastapi import APIRouter

from backend.api.v1 import (
    auth,
    qa,
    claims,
    adjudications,
    guidance,
    knowledge,
    pipelines,
    unified_chat,
)

api_router = APIRouter()

# 把每个子 router 带前缀 + 标签聚合进来
api_router.include_router(auth.router,          prefix="/auth",          tags=["认证"])
api_router.include_router(unified_chat.router,  prefix="/chat",          tags=["AI 助手"])
api_router.include_router(qa.router,            prefix="/qa",            tags=["条款问答"])
api_router.include_router(claims.router,        prefix="/claims",        tags=["案件审核"])
api_router.include_router(adjudications.router, prefix="/adjudications", tags=["核赔决策"])
api_router.include_router(guidance.router,      prefix="/guidance",      tags=["理赔引导"])
api_router.include_router(knowledge.router,     prefix="/knowledge",     tags=["知识库运营"])
api_router.include_router(pipelines.router,     prefix="/pipelines",     tags=["Pipeline"])
