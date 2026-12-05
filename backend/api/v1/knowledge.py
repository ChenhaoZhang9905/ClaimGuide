# backend/api/v1/knowledge.py
# 条款知识库运营接口：查看低置信度待补充问题、补录解读并回写向量库。

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from backend.core.knowledge_base import (
    BGEMEmbedder,
    DocumentChunk,
    KnowledgeBaseClient,
    generate_chunk_id,
)
from backend.dependencies import AsyncSessionLocal, get_current_user
from backend.core.logger import get_logger

router = APIRouter()
logger = get_logger(__name__)

_STAFF_ROLES = {"adjuster", "supervisor", "admin"}
_VALID_STATUS = {"pending", "resolved", "dismissed"}


def _require_staff(current_user: dict) -> None:
    if current_user.get("role") not in _STAFF_ROLES:
        raise HTTPException(status_code=403, detail="仅核赔员及以上角色可访问知识库运营")


class ResolveRequest(BaseModel):
    action: str = "resolved"   # resolved / dismissed
    answer: str | None = Field(
        None, max_length=5000,
        description="核赔员补充的条款解读；action=resolved 时必填",
    )


@router.get("/pending")
async def list_pending(
    status: str = "pending",
    limit: int = 50,
    current_user: dict = Depends(get_current_user),
):
    """列出待补充的条款问题（按时间倒序）。"""
    _require_staff(current_user)
    if status not in _VALID_STATUS:
        raise HTTPException(status_code=400, detail="status 取值非法")

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            text("""
                SELECT q.id, q.question, q.confidence, q.status,
                       q.policy_id, q.created_at, q.answer, q.resolved_at,
                       q.knowledge_chunk_id, p.product_name
                FROM knowledge_pending_queue q
                LEFT JOIN policies p ON p.id = q.policy_id
                WHERE q.tenant_id = :tenant_id AND q.status = :status
                ORDER BY q.created_at DESC
                LIMIT :limit
            """),
            {
                "tenant_id": current_user["tenant_id"],
                "status": status,
                "limit": max(1, min(limit, 200)),
            },
        )).mappings().all()

    return {
        "items": [
            {
                "id": str(r["id"]),
                "question": r["question"],
                "confidence": round(float(r["confidence"] or 0), 4),
                "status": r["status"],
                "policy_id": str(r["policy_id"]) if r["policy_id"] else None,
                "product_name": r["product_name"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "answer": r["answer"],
                "resolved_at": r["resolved_at"].isoformat() if r["resolved_at"] else None,
                "knowledge_chunk_id": r["knowledge_chunk_id"],
            }
            for r in rows
        ],
        "total": len(rows),
    }


def _resolution_content(question: str, answer: str) -> str:
    """把「问题 + 核赔解读」拼成可检索的知识块。"""
    return (
        "【核赔补充解读】\n"
        f"问题：{question}\n"
        f"解读：{answer}\n"
        "（由核赔人员补充，适用于本租户条款咨询）"
    )


async def _write_resolution_to_kb(item_id: str, question: str, answer: str,
                                  policy_id: str, tenant_id: str) -> str:
    """嵌入并写入 Milvus；重复补充时先删旧 chunk，保证幂等。"""
    content = _resolution_content(question, answer)
    chunk_id = generate_chunk_id(content, item_id, 0)
    source_name = f"核赔补充解读 · {question[:30]}"

    def _embed_and_write() -> str:
        embedder = BGEMEmbedder.get_instance()
        dense_list, sparse_list = embedder.encode([content], batch_size=1)
        chunk = DocumentChunk(
            id=chunk_id,
            content=content,
            embedding=dense_list[0],
            sparse_embedding=sparse_list[0],
            policy_id=policy_id,
            document_id=item_id,
            source_name=source_name,
            chunk_type="qa_resolution",
            chunk_index=0,
            version="1",
            tenant_id=tenant_id,
        )
        kb = KnowledgeBaseClient()
        kb.delete_document_chunks(item_id)
        kb.upsert_chunks([chunk])
        return chunk_id

    try:
        return await asyncio.to_thread(_embed_and_write)
    except Exception as e:
        logger.error("knowledge.resolution_write_failed", item_id=item_id, error=str(e))
        raise HTTPException(status_code=503, detail="知识库写入失败，请稍后重试")


async def _delete_resolution_from_kb(item_id: str) -> None:
    """忽略待办时清理旧 chunk；失败只告警，不阻塞状态流转。"""
    try:
        await asyncio.to_thread(KnowledgeBaseClient().delete_document_chunks, item_id)
    except Exception as e:
        logger.warning("knowledge.resolution_delete_failed", item_id=item_id, error=str(e))


@router.post("/pending/{item_id}/resolve")
async def resolve_pending(
    item_id: str,
    req: ResolveRequest,
    current_user: dict = Depends(get_current_user),
):
    """补录核赔解读并回写向量库；dismissed 时只改状态并清理旧 chunk。"""
    _require_staff(current_user)
    if req.action not in ("resolved", "dismissed"):
        raise HTTPException(status_code=400, detail="action 仅支持 resolved / dismissed")

    answer = (req.answer or "").strip()
    if req.action == "resolved" and len(answer) < 10:
        raise HTTPException(status_code=400, detail="补充解读至少 10 个字")

    tenant_id = current_user["tenant_id"]
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            text("""
                SELECT id, question, policy_id, tenant_id, status
                FROM knowledge_pending_queue
                WHERE id = :id AND tenant_id = :tenant_id
            """),
            {"id": item_id, "tenant_id": tenant_id},
        )).mappings().fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="待补充问题不存在")

    chunk_id = None
    if req.action == "resolved":
        chunk_id = await _write_resolution_to_kb(
            item_id=item_id,
            question=row["question"],
            answer=answer,
            policy_id=str(row["policy_id"]) if row["policy_id"] else "",
            tenant_id=row["tenant_id"] or tenant_id,
        )
    else:
        await _delete_resolution_from_kb(item_id)

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                UPDATE knowledge_pending_queue
                SET status = :status,
                    answer = :answer,
                    knowledge_chunk_id = :chunk_id,
                    resolved_by = :resolved_by,
                    resolved_at = NOW()
                WHERE id = :id AND tenant_id = :tenant_id
            """),
            {
                "status": req.action,
                "answer": answer if req.action == "resolved" else None,
                "chunk_id": chunk_id,
                "resolved_by": current_user["user_id"],
                "id": item_id,
                "tenant_id": tenant_id,
            },
        )
        await session.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="待补充问题不存在")

    logger.info("knowledge.pending_resolved", item_id=item_id,
                action=req.action, chunk_id=chunk_id)
    return {"ok": True, "id": item_id, "status": req.action, "chunk_id": chunk_id}
