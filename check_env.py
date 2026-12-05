# check_env.py
# 本地环境自检：PostgreSQL / Milvus 连通性 + 本地模型目录。
# 用法：python check_env.py

import asyncio
import os

from pymilvus import connections, utility
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.config import get_settings

settings = get_settings()


async def check_postgres() -> None:
    engine = create_async_engine(settings.database_url)
    async with engine.connect() as conn:
        value = (await conn.execute(text("SELECT 1"))).scalar()
        print(f"✅ PostgreSQL 连通：{value}（{settings.db_host}:{settings.db_port}/{settings.db_name}）")
    await engine.dispose()


def check_milvus() -> None:
    connections.connect(alias="default", host=settings.milvus_host, port=settings.milvus_port)
    print(f"✅ Milvus 连通，已有集合：{utility.list_collections()}")


def check_models() -> None:
    paths = {
        "BGE-M3": settings.bge_m3_model_path,
        "BGE-Reranker": settings.reranker_model_path,
        "MiniLM 基座": settings.classifier_model_path,
        "MiniLM 微调": settings.finetuned_classifier_path,
    }
    for name, path in paths.items():
        exists = os.path.exists(path)
        print(f"{'✅' if exists else '⚠️ '} {name}：{path}{'' if exists else '（不存在）'}")


async def main() -> None:
    await check_postgres()
    check_milvus()
    check_models()


if __name__ == "__main__":
    asyncio.run(main())
