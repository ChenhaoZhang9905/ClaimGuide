# backend/api/v1/pipelines.py
# 多 Agent Pipeline：一次上传，自动跑「案件初审 → 核赔预审」，停在人工确认点。

import asyncio
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import text

from backend.core.logger import get_logger
from backend.core.pipeline import run_claim_pipeline
from backend.dependencies import AsyncSessionLocal, get_current_user

router = APIRouter()
logger = get_logger(__name__)

MAX_PDF_SIZE = 20 * 1024 * 1024
PIPELINE_TIMEOUT_SECONDS = 15 * 60
_INSURANCE_TYPES = {"auto", "accident", "property"}
_STAFF_ROLES = {"adjuster", "supervisor", "admin"}
_background_tasks: set[asyncio.Task] = set()


def _is_staff(role: str) -> bool:
    return role in _STAFF_ROLES


def _loads(value, default):
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


async def _mark_failed(pipeline_id: str, error_msg: str) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            text("""
                UPDATE pipeline_runs
                SET status = 'failed', error_msg = :error_msg, updated_at = NOW()
                WHERE id = :pipeline_id AND status = 'running'
            """),
            {"pipeline_id": pipeline_id, "error_msg": error_msg[:1000]},
        )
        await session.commit()


def _on_task_done(t: asyncio.Task, pipeline_id: str) -> None:
    _background_tasks.discard(t)
    if not t.cancelled() and t.exception() is None:
        return
    msg = "Pipeline 被服务重启中断，请重新提交" if t.cancelled() else f"Pipeline 执行失败：{t.exception()}"
    try:
        asyncio.get_running_loop().create_task(_mark_failed(pipeline_id, msg))
    except RuntimeError:
        pass


@router.post("/claim-process", status_code=202)
async def start_claim_pipeline(
    file: UploadFile = File(...),
    case_id: str | None = Form(None),
    claim_type: str = Form("auto"),
    policy_no: str | None = Form(None),
    claim_amount: float | None = Form(None),
    current_user: dict = Depends(get_current_user),
):
    """上传案件 PDF，自动执行「初审 → 核赔预审」，返回 202 + pipeline_id。"""
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="仅支持 PDF 格式（扫描件请先经 OCR 前置系统转文本）")
    if claim_type not in _INSURANCE_TYPES:
        raise HTTPException(status_code=400, detail="险种仅支持 auto / accident / property")

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(file_bytes) > MAX_PDF_SIZE:
        raise HTTPException(status_code=413, detail="文件过大，最大支持 20MB")

    pipeline_id = str(uuid.uuid4())
    review_id = str(uuid.uuid4())
    claimant_id = current_user["user_id"]
    tenant_id = current_user["tenant_id"]

    tmp_path = os.path.join(tempfile.gettempdir(), f"{pipeline_id}_claim.pdf")
    with open(tmp_path, "wb") as f:
        f.write(file_bytes)

    try:
        async with AsyncSessionLocal() as session:
            if case_id:
                row = (await session.execute(
                    text("""
                        SELECT id, claimant_id FROM claim_cases
                        WHERE id = :case_id AND tenant_id = :tenant_id
                    """),
                    {"case_id": case_id, "tenant_id": tenant_id},
                )).mappings().fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="案件不存在")
                if row["claimant_id"] != claimant_id and not _is_staff(current_user["role"]):
                    raise HTTPException(status_code=403, detail="无权为该案件上传材料")
            else:
                case_id = str(uuid.uuid4())
                case_no = f"CLM{datetime.now().strftime('%Y%m%d')}{uuid.uuid4().hex[:6].upper()}"
                await session.execute(
                    text("""
                        INSERT INTO claim_cases
                            (id, tenant_id, case_no, claimant_id, policy_no, claim_type,
                             reported_at, claim_amount, description, status)
                        VALUES
                            (:id, :tenant_id, :case_no, :claimant_id, :policy_no, :claim_type,
                             NOW(), :claim_amount, :description, 'reviewing')
                    """),
                    {
                        "id": case_id, "tenant_id": tenant_id, "case_no": case_no,
                        "claimant_id": claimant_id, "policy_no": policy_no,
                        "claim_type": claim_type, "claim_amount": claim_amount,
                        "description": file.filename,
                    },
                )

            await session.execute(
                text("""
                    INSERT INTO claim_reviews
                        (id, tenant_id, case_id, claimant_id, case_file_path, status)
                    VALUES
                        (:id, :tenant_id, :case_id, :claimant_id, :case_file_path, 'processing')
                """),
                {
                    "id": review_id, "tenant_id": tenant_id, "case_id": case_id,
                    "claimant_id": claimant_id,
                    "case_file_path": f"pipelines/{pipeline_id}/{review_id}.pdf",
                },
            )
            await session.execute(
                text("""
                    INSERT INTO pipeline_runs
                        (id, tenant_id, claimant_id, case_id, review_id, status, current_step)
                    VALUES
                        (:id, :tenant_id, :claimant_id, :case_id, :review_id, 'running', 'review')
                """),
                {
                    "id": pipeline_id, "tenant_id": tenant_id, "claimant_id": claimant_id,
                    "case_id": case_id, "review_id": review_id,
                },
            )
            await session.commit()
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    task = asyncio.create_task(run_claim_pipeline(
        pipeline_id=pipeline_id, review_id=review_id, case_id=case_id,
        local_path=tmp_path, tenant_id=tenant_id, claimant_id=claimant_id,
    ))
    _background_tasks.add(task)
    task.add_done_callback(lambda t: _on_task_done(t, pipeline_id))
    logger.info("pipeline.started", pipeline_id=pipeline_id,
                review_id=review_id, case_id=case_id)

    return {
        "pipeline_id": pipeline_id,
        "review_id": review_id,
        "case_id": case_id,
        "status": "running",
        "current_step": "review",
        "message": "Pipeline 已启动：案件初审 → 核赔预审，停在人工确认点。",
    }


@router.get("/{pipeline_id}")
async def get_pipeline(
    pipeline_id: str,
    current_user: dict = Depends(get_current_user),
):
    """查询 Pipeline 进度：初审分数、核赔状态、当前步骤。"""
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            text("""
                SELECT p.*, c.case_no AS case_no,
                       r.status AS review_status, r.scores AS review_scores,
                       r.summary AS review_summary, r.issues AS review_issues,
                       a.id AS adj_id, a.status AS adj_status, a.decision AS adj_decision,
                       a.ai_amount AS adj_ai_amount, a.approved_amount AS adj_approved
                FROM pipeline_runs p
                LEFT JOIN claim_cases c ON c.id = p.case_id
                LEFT JOIN claim_reviews r ON r.id = p.review_id
                LEFT JOIN claim_adjudications a ON a.review_id = p.review_id
                WHERE p.id = :pipeline_id AND p.tenant_id = :tenant_id
            """),
            {"pipeline_id": pipeline_id, "tenant_id": current_user["tenant_id"]},
        )).mappings().fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Pipeline 不存在")
    if not _is_staff(current_user["role"]) and row["claimant_id"] != current_user["user_id"]:
        raise HTTPException(status_code=403, detail="无权查看该 Pipeline")

    status = row["status"]
    updated_at = row["updated_at"]
    if updated_at is not None and updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    if (status == "running" and updated_at is not None
            and (datetime.now(timezone.utc) - updated_at).total_seconds() >= PIPELINE_TIMEOUT_SECONDS):
        await _mark_failed(pipeline_id, "Pipeline 超时未完成，请重新提交")
        status = "failed"

    adj_status = row["adj_status"]
    if status == "running":
        if adj_status == "pending_review":
            status = "awaiting_review"
        elif adj_status == "published":
            status = "published"
        elif row["review_status"] == "done":
            status = "running"

    current_step = row["current_step"]
    if adj_status in ("pending_review",):
        current_step = "adjudication"
    elif adj_status == "published":
        current_step = "done"
    elif row["review_status"] == "done":
        current_step = "adjudication"

    scores = _loads(row["review_scores"], {})
    summary = _loads(row["review_summary"], {})
    issues = _loads(row["review_issues"], [])
    # 推导状态可能比 pipeline_runs 落库早一步，回退取核赔单 ID
    adjudication_id = row["adjudication_id"] or row["adj_id"]

    return {
        "pipeline_id": row["id"],
        "status": status,
        "current_step": current_step,
        "case_no": row["case_no"],
        "review_id": str(row["review_id"]) if row["review_id"] else None,
        "case_id": str(row["case_id"]) if row["case_id"] else None,
        "adjudication_id": str(adjudication_id) if adjudication_id else None,
        "review": {
            "status": row["review_status"],
            "weighted_score": scores.get("weighted_score"),
            "recommendation": summary.get("recommendation"),
            "risk_level": summary.get("risk_level"),
            "issues_count": len(issues) if isinstance(issues, list) else 0,
        },
        "adjudication": {
            "status": adj_status,
            "decision": row["adj_decision"],
            "ai_amount": float(row["adj_ai_amount"]) if row["adj_ai_amount"] is not None else None,
            "approved_amount": float(row["adj_approved"]) if row["adj_approved"] is not None else None,
        },
        "error_msg": row["error_msg"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


@router.get("")
async def list_pipelines(
    limit: int = 20,
    current_user: dict = Depends(get_current_user),
):
    """最近的 Pipeline 运行记录。"""
    staff = _is_staff(current_user["role"])
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            text("""
                SELECT p.id, p.status, p.current_step, p.review_id, p.adjudication_id,
                       p.error_msg, p.created_at,
                       c.case_no
                FROM pipeline_runs p
                LEFT JOIN claim_cases c ON c.id = p.case_id
                WHERE p.tenant_id = :tenant_id
                  AND (:is_staff OR p.claimant_id = :user_id)
                ORDER BY p.created_at DESC
                LIMIT :limit
            """),
            {
                "tenant_id": current_user["tenant_id"],
                "is_staff": staff,
                "user_id": current_user["user_id"],
                "limit": max(1, min(limit, 100)),
            },
        )).mappings().all()

    return {
        "items": [
            {
                "pipeline_id": str(r["id"]),
                "status": r["status"],
                "current_step": r["current_step"],
                "review_id": str(r["review_id"]) if r["review_id"] else None,
                "adjudication_id": str(r["adjudication_id"]) if r["adjudication_id"] else None,
                "case_no": r["case_no"],
                "error_msg": r["error_msg"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ],
        "total": len(rows),
    }
