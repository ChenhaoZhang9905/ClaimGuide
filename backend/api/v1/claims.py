import asyncio
import os
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text

from backend.agents.claim_review.graph import build_claim_review_graph
from backend.core.logger import get_logger
from backend.dependencies import AsyncSessionLocal, get_current_user

router = APIRouter()
logger = get_logger(__name__)

# 图实例：每次请求新建（图本身无状态，checkpoint 不用于本 Agent）
def _get_graph():
    return build_claim_review_graph()

# GC 保护：模块级集合持有后台任务的强引用，防止被垃圾回收
_background_tasks: set[asyncio.Task] = set()
CLAIM_REVIEW_TIMEOUT_SECONDS = 10 * 60          # 案件材料通常更长，超时阈值 10 分钟

_INSURANCE_TYPES = {"auto", "accident", "property"}


class ClaimCaseCreate(BaseModel):
    claim_type:   str   = Field("auto", description="险种：auto/accident/property")
    policy_no:    str | None = Field(None, description="保单号（可选）")
    claim_amount: float | None = Field(None, description="索赔金额（元）")
    description:  str | None = Field(None, description="案情简述")


def _is_staff(role: str) -> bool:
    return role in ("adjuster", "supervisor", "admin")


async def _mark_review_failed(review_id: str, error_msg: str) -> None:
    """把仍处于 processing 的记录标记为 failed（幂等：仅当当前是 processing 才改）。"""
    async with AsyncSessionLocal() as session:
        await session.execute(
            text("""
                UPDATE claim_reviews
                SET status = 'failed', error_msg = :error_msg, updated_at = NOW()
                WHERE id = :review_id AND status = 'processing'
            """),
            {"review_id": review_id, "error_msg": error_msg[:1000]},
        )
        await session.commit()


@router.post("/cases")
async def create_claim_case(
    req: ClaimCaseCreate,
    current_user: dict = Depends(get_current_user),
):
    """登记一个理赔案件（报案），返回 case_id，供材料上传与理赔引导关联。"""
    if req.claim_type not in _INSURANCE_TYPES:
        raise HTTPException(status_code=400, detail="险种仅支持 auto / accident / property")

    case_id = str(uuid.uuid4())
    case_no = f"CLM{datetime.now().strftime('%Y%m%d')}{uuid.uuid4().hex[:6].upper()}"
    async with AsyncSessionLocal() as session:
        await session.execute(
            text("""
                INSERT INTO claim_cases
                    (id, tenant_id, case_no, claimant_id, policy_no, claim_type,
                     reported_at, claim_amount, description, status)
                VALUES
                    (:id, :tenant_id, :case_no, :claimant_id, :policy_no, :claim_type,
                     NOW(), :claim_amount, :description, 'reported')
            """),
            {
                "id": case_id,
                "tenant_id": current_user["tenant_id"],
                "case_no": case_no,
                "claimant_id": current_user["user_id"],
                "policy_no": req.policy_no,
                "claim_type": req.claim_type,
                "claim_amount": req.claim_amount,
                "description": req.description,
            },
        )
        await session.commit()

    return {"case_id": case_id, "case_no": case_no, "status": "reported"}


@router.get("/cases")
async def list_claim_cases(current_user: dict = Depends(get_current_user)):
    """列出案件：报案人看自己的，核赔/主管看全部。"""
    staff = _is_staff(current_user["role"])
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                SELECT id, case_no, claim_type, policy_no, claim_amount, status,
                       incident_date, reported_at, created_at
                FROM claim_cases
                WHERE tenant_id = :tenant_id
                  AND (:is_staff OR claimant_id = :claimant_id)
                ORDER BY created_at DESC
                LIMIT 100
            """),
            {
                "tenant_id": current_user["tenant_id"],
                "is_staff": staff,
                "claimant_id": current_user["user_id"],
            },
        )
        rows = result.mappings().all()

    return {
        "items": [
            {
                "case_id": row["id"],
                "case_no": row["case_no"],
                "claim_type": row["claim_type"],
                "policy_no": row["policy_no"],
                "claim_amount": float(row["claim_amount"]) if row["claim_amount"] is not None else None,
                "status": row["status"],
                "incident_date": row["incident_date"].isoformat() if row["incident_date"] else None,
                "reported_at": row["reported_at"].isoformat() if row["reported_at"] else None,
            }
            for row in rows
        ],
        "total": len(rows),
    }


@router.post("/upload", status_code=202)
async def upload_claim_materials(
    file: UploadFile = File(...),
    case_id: str | None = Form(None),
    claim_type: str = Form("auto"),
    policy_no: str | None = Form(None),
    claim_amount: float | None = Form(None),
    current_user: dict = Depends(get_current_user),
):
    """上传 PDF 案件材料，触发异步智能初审，立即返回 review_id。"""
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="仅支持 PDF 格式（扫描件请先经 OCR 前置系统转文本）")
    if claim_type not in _INSURANCE_TYPES:
        raise HTTPException(status_code=400, detail="险种仅支持 auto / accident / property")

    review_id = str(uuid.uuid4())
    claimant_id = current_user["user_id"]
    tenant_id = current_user["tenant_id"]

    # 1. 读取并校验文件
    MAX_PDF_SIZE = 20 * 1024 * 1024
    file_bytes = await file.read()
    if len(file_bytes) > MAX_PDF_SIZE:
        raise HTTPException(status_code=413, detail="文件过大，最大支持 20MB")
    if not file_bytes:
        raise HTTPException(status_code=400, detail="上传文件为空")

    import tempfile
    tmp_path = os.path.join(tempfile.gettempdir(), f"{review_id}_claim.pdf")
    with open(tmp_path, "wb") as f:
        f.write(file_bytes)
    logger.info("upload_claim.file_saved", review_id=review_id, tmp_path=tmp_path)

    # 2. 校验/创建案件，写入 claim_reviews 初始记录
    async with AsyncSessionLocal() as session:
        if case_id:
            row = (await session.execute(
                text("""
                    SELECT id, claimant_id, status FROM claim_cases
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
                "case_file_path": f"claims/{claimant_id}/{review_id}.pdf",
            },
        )
        await session.execute(
            text("""
                UPDATE claim_cases SET status = 'reviewing', updated_at = NOW()
                WHERE id = :case_id
            """),
            {"case_id": case_id},
        )
        await session.commit()

    # 3. 准备初始 State，后台启动图执行
    initial_state = {
        "messages": [], "claimant_id": claimant_id, "tenant_id": tenant_id,
        "review_id": review_id, "case_id": case_id,
        "case_file_path": "", "local_path": tmp_path,
        "raw_text": "", "page_count": 0, "structured": None,
        "dimension_scores": [], "weighted_score": 0.0, "issues": [],
        "summary": None, "fallback_used": False, "structured_output": None,
    }

    def _on_task_done(t: asyncio.Task):
        """任务结束回调：移除引用、清理临时文件、失败则标记 failed。"""
        _background_tasks.discard(t)
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        mark_failed_msg = None
        if t.cancelled():
            mark_failed_msg = "审查任务被服务重启中断，请重试。"
            logger.warning("claim_review.background_task_cancelled", review_id=review_id)
        else:
            exc = t.exception()
            if exc:
                mark_failed_msg = f"审查任务执行失败：{exc}"
                logger.error("claim_review.background_task_failed", review_id=review_id,
                             error=str(exc), exc_info=exc)
        if mark_failed_msg:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(_mark_review_failed(review_id, mark_failed_msg))
            except RuntimeError:
                pass

    graph = _get_graph()
    task = asyncio.create_task(graph.ainvoke(initial_state))
    _background_tasks.add(task)
    task.add_done_callback(_on_task_done)
    logger.info("upload_claim.task_started", review_id=review_id, case_id=case_id)

    return {
        "review_id": review_id, "case_id": case_id, "status": "processing",
        "message": "案件材料已上传，AI 正在初审，预计 30-60 秒完成。",
    }


@router.get("/reviews/{review_id}")
async def get_review(review_id: str, current_user: dict = Depends(get_current_user)):
    """查询案件初审状态/结果。processing / done / failed / 404。"""
    staff = _is_staff(current_user["role"])
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                SELECT r.id, r.case_id, r.status, r.structured_data, r.scores, r.issues,
                       r.summary, r.error_msg, r.created_at, r.updated_at,
                       c.case_no, c.claim_type
                FROM claim_reviews r
                LEFT JOIN claim_cases c ON c.id = r.case_id
                WHERE r.id = :review_id AND r.tenant_id = :tenant_id
                  AND (:is_staff OR r.claimant_id = :claimant_id)
            """),
            {
                "review_id": review_id,
                "tenant_id": current_user["tenant_id"],
                "is_staff": staff,
                "claimant_id": current_user["user_id"],
            },
        )
        row = result.mappings().fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="审查记录不存在")

    if row["status"] == "processing":
        last_ts = row["updated_at"] or row["created_at"]
        if isinstance(last_ts, datetime):
            elapsed = (datetime.now(timezone.utc) - last_ts).total_seconds()
            if elapsed >= CLAIM_REVIEW_TIMEOUT_SECONDS:
                timeout_msg = "审查任务超时或被中断，请重新上传后重试。"
                await _mark_review_failed(review_id, timeout_msg)
                return {"review_id": review_id, "status": "failed", "error_msg": timeout_msg}
        return {"review_id": review_id, "status": "processing"}

    if row["status"] == "failed":
        return {"review_id": review_id, "status": "failed",
                "error_msg": row["error_msg"] or "审查任务失败，请重新上传。"}

    # status == done：JSONB 列已被 asyncpg 自动反序列化为 dict/list
    def _to_dict(v):
        if v is None:
            return {}
        if isinstance(v, (dict, list)):
            return v
        import json as _json
        return _json.loads(v)

    scores_data = _to_dict(row["scores"])
    issues_data = row["issues"] if isinstance(row["issues"], list) else _to_dict(row["issues"])
    return {
        "review_id": review_id,
        "case_id": row["case_id"],
        "case_no": row["case_no"],
        "claim_type": row["claim_type"],
        "status": "done",
        "weighted_score": scores_data.get("weighted_score", 0),
        "dimension_scores": scores_data.get("dimension_scores", []),
        "issues": issues_data,
        "summary": _to_dict(row["summary"]),
        "structured": _to_dict(row["structured_data"]),
    }


@router.delete("/reviews/{review_id}", status_code=204)
async def delete_review(review_id: str, current_user: dict = Depends(get_current_user)):
    """删除审查记录（报案人只能删自己的）。"""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                DELETE FROM claim_reviews
                WHERE id = :review_id AND claimant_id = :claimant_id
            """),
            {"review_id": review_id, "claimant_id": current_user["user_id"]},
        )
        await session.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="记录不存在")


@router.get("/reviews")
async def list_reviews(current_user: dict = Depends(get_current_user)):
    """列出历史案件初审记录（摘要，按时间倒序）。"""
    staff = _is_staff(current_user["role"])
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                SELECT r.id, r.case_id, r.status, r.created_at,
                       c.case_no, c.claim_type,
                       (r.scores::jsonb ->> 'weighted_score')::float AS weighted_score
                FROM claim_reviews r
                LEFT JOIN claim_cases c ON c.id = r.case_id
                WHERE r.tenant_id = :tenant_id
                  AND (:is_staff OR r.claimant_id = :claimant_id)
                ORDER BY r.created_at DESC
                LIMIT 50
            """),
            {
                "tenant_id": current_user["tenant_id"],
                "is_staff": staff,
                "claimant_id": current_user["user_id"],
            },
        )
        rows = result.mappings().all()

    items = [
        {
            "review_id": row["id"], "case_id": row["case_id"], "status": row["status"],
            "case_no": row["case_no"], "claim_type": row["claim_type"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "weighted_score": row["weighted_score"],
        }
        for row in rows
    ]
    return {"items": items, "total": len(items)}


@router.get("/policies")
async def list_policies(current_user: dict = Depends(get_current_user)):
    """列出在售条款/产品，供问答限定检索范围与案件登记选择。"""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                SELECT id, policy_no, product_name, insurance_type, version,
                       effective_date, expiry_date
                FROM policies
                WHERE tenant_id = :tenant_id AND is_active = TRUE
                ORDER BY insurance_type, product_name
            """),
            {"tenant_id": current_user["tenant_id"]},
        )
        rows = result.mappings().all()

    return {
        "items": [
            {
                "policy_id": row["id"], "policy_no": row["policy_no"],
                "product_name": row["product_name"], "insurance_type": row["insurance_type"],
                "version": row["version"],
                "effective_date": row["effective_date"].isoformat() if row["effective_date"] else None,
                "expiry_date": row["expiry_date"].isoformat() if row["expiry_date"] else None,
            }
            for row in rows
        ],
        "total": len(rows),
    }
