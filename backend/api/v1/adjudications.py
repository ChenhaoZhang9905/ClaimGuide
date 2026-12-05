# backend/api/v1/adjudications.py

import asyncio
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from langgraph.types import Command
from pydantic import BaseModel, Field
from sqlalchemy import text

from backend.agents.adjudication.graph import adjudication_graph
from backend.agents.adjudication.state import AdjusterDecision
from backend.core.logger import get_logger
from backend.core.memory import delete_thread_checkpoint
from backend.dependencies import AsyncSessionLocal, get_current_user

router = APIRouter()
logger = get_logger(__name__)

# 后台预审任务强引用，避免被 GC；确认锁避免重复 resume
_background_tasks: set[asyncio.Task] = set()
_confirm_locks: dict[str, asyncio.Lock] = {}
ADJUDICATION_TIMEOUT_SECONDS = 5 * 60

_DECISIONS = {"pay", "partial_pay", "reject", "supplement", "investigate"}
_STAFF_ROLES = {"adjuster", "supervisor", "admin"}


class StartAdjudicationRequest(BaseModel):
    review_id: str = Field(..., description="初审报告 ID")
    policy_id: str | None = Field(None, description="保单 ID（缺省时从案件读取）")


class ConfirmRequest(BaseModel):
    action: str = Field("approve", description="approve 通过 / modify 修改")
    decision: str = Field(..., description="pay/partial_pay/reject/supplement/investigate")
    approved_amount: float = Field(0, ge=0, description="核定赔付金额（元）")
    modifications: list[dict] = Field(default_factory=list)
    comment: str = Field("", max_length=2000)


def _is_staff(role: str) -> bool:
    return role in _STAFF_ROLES


def _config(adjudication_id: str) -> dict:
    return {"configurable": {"thread_id": f"adjudication_{adjudication_id}"}}


def _build_initial_state(adjudication_id: str, tenant_id: str, review, policy_id: str,
                         adjuster_id: str) -> dict:
    """构造核赔图的初始 State；首次发起与失败重试共用。"""
    return {
        "messages": [],
        "tenant_id": tenant_id,
        "adjudication_id": adjudication_id,
        "case_id": str(review["case_id"]),
        "review_id": str(review["id"]),
        "policy_id": policy_id or (str(review["policy_id"]) if review["policy_id"] else ""),
        "claimant_id": str(review["claimant_id"]) if review["claimant_id"] else "",
        "adjuster_id": adjuster_id,
        "case_profile": {}, "review_summary": {}, "policy_context": {},
        "rule_results": [], "clause_results": [], "amount_result": None,
        "pre_review_summary": {}, "risk_flags": [], "risk_summary": "",
        "adjuster_notified": False, "adjuster_decision": None,
        "final_result": None, "published": False,
        "fallback_used": False, "structured_output": None,
    }


def _launch_adjudication(initial_state: dict, adjudication_id: str) -> None:
    """后台跑核赔图，强引用防 GC，异常落库。"""
    task = asyncio.create_task(
        adjudication_graph.ainvoke(initial_state, config=_config(adjudication_id)))
    _background_tasks.add(task)
    task.add_done_callback(lambda t: _on_task_done(t, adjudication_id))


def _loads(value, default):
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


async def _mark_failed(adjudication_id: str, error_msg: str) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            text("""
                UPDATE claim_adjudications
                SET status = 'failed', error_msg = :error_msg, updated_at = NOW()
                WHERE id = :adjudication_id AND status = 'processing'
            """),
            {"adjudication_id": adjudication_id, "error_msg": error_msg[:1000]},
        )
        await session.commit()


def _on_task_done(t: asyncio.Task, adjudication_id: str):
    _background_tasks.discard(t)
    if t.cancelled():
        logger.warning("adjudication.task_cancelled", adjudication_id=adjudication_id)
        try:
            asyncio.get_running_loop().create_task(
                _mark_failed(adjudication_id, "预审任务被服务重启中断，请重新发起。"))
        except RuntimeError:
            pass
        return
    exc = t.exception()
    if exc:
        logger.error("adjudication.task_failed", adjudication_id=adjudication_id,
                     error=str(exc), exc_info=exc)
        try:
            asyncio.get_running_loop().create_task(
                _mark_failed(adjudication_id, f"预审任务执行失败：{exc}"))
        except RuntimeError:
            pass


@router.post("", status_code=202)
async def start_adjudication(
    req: StartAdjudicationRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    基于已完成的初审报告发起核赔预审。
    立即返回 adjudication_id，预审在后台完成三轨计算后进入 pending_review。
    """
    if not _is_staff(current_user["role"]):
        raise HTTPException(status_code=403, detail="仅核赔员及以上角色可发起核赔")

    tenant_id = current_user["tenant_id"]
    async with AsyncSessionLocal() as session:
        review = (await session.execute(
            text("""
                SELECT r.id, r.case_id, r.claimant_id, r.status,
                       c.policy_id, c.case_no
                FROM claim_reviews r
                JOIN claim_cases c ON c.id = r.case_id
                WHERE r.id = :review_id AND r.tenant_id = :tenant_id
            """),
            {"review_id": req.review_id, "tenant_id": tenant_id},
        )).mappings().fetchone()
        if not review:
            raise HTTPException(status_code=404, detail="初审报告不存在")
        if review["status"] != "done":
            raise HTTPException(status_code=409, detail="初审尚未完成，无法发起核赔")

        existing = (await session.execute(
            text("""
                SELECT id, status, updated_at FROM claim_adjudications
                WHERE review_id = :review_id AND tenant_id = :tenant_id
            """),
            {"review_id": req.review_id, "tenant_id": tenant_id},
        )).mappings().fetchone()

        retried = False
        if existing:
            status = existing["status"]
            updated_at = existing["updated_at"]
            if updated_at is not None and updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
            # processing 超过阈值视为任务已死（服务重启 / 进程被杀），允许重试
            stale = (
                status == "processing"
                and updated_at is not None
                and (datetime.now(timezone.utc) - updated_at).total_seconds()
                >= ADJUDICATION_TIMEOUT_SECONDS
            )

            if status != "failed" and not stale:
                return {
                    "adjudication_id": existing["id"],
                    "review_id": req.review_id,
                    "case_id": review["case_id"],
                    "status": status,
                    "retried": False,
                    "message": "该初审报告已存在核赔单",
                }

            adjudication_id = str(existing["id"])
            # 必须先清旧断点：同一个 thread_id 残留 checkpoint 会让图从失败处续跑
            await delete_thread_checkpoint(f"adjudication_{adjudication_id}")

            await session.execute(
                text("DELETE FROM claim_adjudication_items WHERE adjudication_id = :id"),
                {"id": adjudication_id},
            )
            await session.execute(
                text("""
                    UPDATE claim_adjudications
                    SET status = 'processing',
                        decision = NULL, ai_amount = NULL, approved_amount = NULL,
                        pre_review_summary = NULL, risk_flags = NULL,
                        final_result = NULL, error_msg = NULL, updated_at = NOW()
                    WHERE id = :id
                """),
                {"id": adjudication_id},
            )
            await session.execute(
                text("""
                    UPDATE claim_cases
                    SET status = 'pending_decision', updated_at = NOW()
                    WHERE id = :case_id
                """),
                {"case_id": review["case_id"]},
            )
            retried = True
            logger.info("adjudication.retry", adjudication_id=adjudication_id,
                        previous_status=status, stale=stale)
        else:
            adjudication_id = str(uuid.uuid4())
            await session.execute(
                text("""
                    INSERT INTO claim_adjudications
                        (id, tenant_id, case_id, review_id, adjuster_id, status)
                    VALUES
                        (:id, :tenant_id, :case_id, :review_id, :adjuster_id, 'processing')
                """),
                {
                    "id": adjudication_id, "tenant_id": tenant_id,
                    "case_id": review["case_id"], "review_id": review["id"],
                    "adjuster_id": current_user["user_id"],
                },
            )
            await session.execute(
                text("""
                    UPDATE claim_cases
                    SET status = 'pending_decision', updated_at = NOW()
                    WHERE id = :case_id AND status = 'reviewing'
                """),
                {"case_id": review["case_id"]},
            )

        await session.commit()

    initial_state = _build_initial_state(
        adjudication_id=adjudication_id,
        tenant_id=tenant_id,
        review=review,
        policy_id=req.policy_id or "",
        adjuster_id=current_user["user_id"],
    )
    _launch_adjudication(initial_state, adjudication_id)
    logger.info("adjudication.task_started", adjudication_id=adjudication_id,
                review_id=req.review_id, retried=retried)

    return {
        "adjudication_id": adjudication_id,
        "review_id": req.review_id,
        "case_id": review["case_id"],
        "status": "processing",
        "retried": retried,
        "message": "核赔预审已重新启动" if retried else "核赔预审已启动，三轨计算预计 20-60 秒完成。",
    }


@router.get("/pending")
async def list_pending_adjudications(current_user: dict = Depends(get_current_user)):
    """核赔工作台：待人工确认的核赔单。"""
    if not _is_staff(current_user["role"]):
        raise HTTPException(status_code=403, detail="无权访问核赔工作台")

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            text("""
                SELECT a.id, a.case_id, a.review_id, a.ai_amount, a.status,
                       a.created_at, c.case_no, c.claim_type, c.claim_amount,
                       COALESCE(jsonb_array_length(a.risk_flags), 0) AS risk_count
                FROM claim_adjudications a
                JOIN claim_cases c ON c.id = a.case_id
                WHERE a.tenant_id = :tenant_id AND a.status = 'pending_review'
                ORDER BY a.created_at ASC
                LIMIT 100
            """),
            {"tenant_id": current_user["tenant_id"]},
        )).mappings().all()

    return {
        "items": [
            {
                "adjudication_id": r["id"], "case_id": r["case_id"],
                "review_id": r["review_id"], "case_no": r["case_no"],
                "claim_type": r["claim_type"],
                "claim_amount": float(r["claim_amount"]) if r["claim_amount"] is not None else None,
                "ai_amount": float(r["ai_amount"]) if r["ai_amount"] is not None else None,
                "risk_count": r["risk_count"], "status": r["status"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ],
        "total": len(rows),
    }


@router.get("")
async def list_adjudications(current_user: dict = Depends(get_current_user)):
    """列出核赔单：核赔员/主管看全部，报案人看自己案件的最终结论。"""
    staff = _is_staff(current_user["role"])
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            text("""
                SELECT a.id, a.case_id, a.review_id, a.status, a.decision,
                       a.ai_amount, a.approved_amount, a.created_at, a.updated_at,
                       c.case_no, c.claim_type, c.claimant_id
                FROM claim_adjudications a
                JOIN claim_cases c ON c.id = a.case_id
                WHERE a.tenant_id = :tenant_id
                  AND (:is_staff OR (c.claimant_id = :user_id AND a.status = 'published'))
                ORDER BY a.created_at DESC
                LIMIT 100
            """),
            {
                "tenant_id": current_user["tenant_id"],
                "is_staff": staff,
                "user_id": current_user["user_id"],
            },
        )).mappings().all()

    return {
        "items": [
            {
                "adjudication_id": r["id"], "case_id": r["case_id"],
                "review_id": r["review_id"], "case_no": r["case_no"],
                "claim_type": r["claim_type"], "status": r["status"],
                "decision": r["decision"],
                "ai_amount": float(r["ai_amount"]) if r["ai_amount"] is not None else None,
                "approved_amount": float(r["approved_amount"]) if r["approved_amount"] is not None else None,
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ],
        "total": len(rows),
    }


@router.get("/by-review/{review_id}")
async def get_by_review(review_id: str, current_user: dict = Depends(get_current_user)):
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            text("""
                SELECT id FROM claim_adjudications
                WHERE review_id = :review_id AND tenant_id = :tenant_id
            """),
            {"review_id": review_id, "tenant_id": current_user["tenant_id"]},
        )).mappings().fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="该初审报告尚未发起核赔")
    return await get_adjudication(str(row["id"]), current_user)


@router.get("/{adjudication_id}")
async def get_adjudication(
    adjudication_id: str,
    current_user: dict = Depends(get_current_user),
):
    """核赔单详情：核赔员可见完整预审与逐项明细，报案人仅见已发布结论。"""
    staff = _is_staff(current_user["role"])
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            text("""
                SELECT a.*, c.case_no, c.claim_type, c.claim_amount,
                       c.claimant_id, c.description, c.incident_date
                FROM claim_adjudications a
                JOIN claim_cases c ON c.id = a.case_id
                WHERE a.id = :adjudication_id AND a.tenant_id = :tenant_id
            """),
            {"adjudication_id": adjudication_id, "tenant_id": current_user["tenant_id"]},
        )).mappings().fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="核赔单不存在")

        if not staff:
            if row["claimant_id"] != current_user["user_id"]:
                raise HTTPException(status_code=403, detail="无权查看该核赔单")
            if row["status"] != "published":
                raise HTTPException(status_code=403, detail="核赔结论尚未发布")

        items = []
        if staff:
            items = (await session.execute(
                text("""
                    SELECT item_type, item_key, item_desc, ai_score, ai_opinion,
                           ai_evidence, final_score, reviewer_comment, needs_review
                    FROM claim_adjudication_items
                    WHERE adjudication_id = :adjudication_id
                    ORDER BY item_type, item_key
                """),
                {"adjudication_id": adjudication_id},
            )).mappings().all()

    base = {
        "adjudication_id": row["id"], "case_id": row["case_id"],
        "review_id": row["review_id"], "case_no": row["case_no"],
        "claim_type": row["claim_type"],
        "claim_amount": float(row["claim_amount"]) if row["claim_amount"] is not None else None,
        "status": row["status"],
        "ai_amount": float(row["ai_amount"]) if row["ai_amount"] is not None else None,
        "approved_amount": float(row["approved_amount"]) if row["approved_amount"] is not None else None,
        "decision": row["decision"],
        "error_msg": row["error_msg"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }

    if not staff:
        # 报案人只看到结论与核定金额，不暴露内部风险标记与核赔备注
        final = _loads(row["final_result"], {})
        return {
            **base,
            "final_result": {
                "decision": final.get("decision"),
                "approved_amount": final.get("approved_amount"),
                "comment": final.get("comment", ""),
            },
        }

    return {
        **base,
        "pre_review_summary": _loads(row["pre_review_summary"], {}),
        "risk_flags": _loads(row["risk_flags"], []),
        "final_result": _loads(row["final_result"], {}),
        "items": [
            {
                "item_type": i["item_type"], "item_key": i["item_key"],
                "item_desc": i["item_desc"], "ai_score": i["ai_score"],
                "ai_opinion": i["ai_opinion"], "ai_evidence": i["ai_evidence"],
                "final_score": i["final_score"],
                "reviewer_comment": i["reviewer_comment"],
                "needs_review": i["needs_review"],
            }
            for i in items
        ],
    }


@router.post("/{adjudication_id}/confirm")
async def confirm_adjudication(
    adjudication_id: str,
    req: ConfirmRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    核赔员确认：通过 Command(resume=...) 恢复被 interrupt 冻结的图，
    依次执行 apply_adjuster_decision → publish_decision。
    """
    if not _is_staff(current_user["role"]):
        raise HTTPException(status_code=403, detail="仅核赔员及以上角色可确认核赔决定")
    if req.action not in ("approve", "modify"):
        raise HTTPException(status_code=400, detail="action 仅支持 approve / modify")
    if req.decision not in _DECISIONS:
        raise HTTPException(status_code=400, detail="decision 取值非法")

    lock = _confirm_locks.setdefault(adjudication_id, asyncio.Lock())
    async with lock:
        async with AsyncSessionLocal() as session:
            row = (await session.execute(
                text("""
                    SELECT a.status, a.case_id, c.claim_amount, c.claimant_id
                    FROM claim_adjudications a
                    JOIN claim_cases c ON c.id = a.case_id
                    WHERE a.id = :adjudication_id AND a.tenant_id = :tenant_id
                """),
                {"adjudication_id": adjudication_id,
                 "tenant_id": current_user["tenant_id"]},
            )).mappings().fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="核赔单不存在")
            if row["status"] == "published":
                return await get_adjudication(adjudication_id, current_user)
            if row["status"] == "processing":
                raise HTTPException(status_code=409, detail="AI 预审尚未完成，请稍后再确认")
            if row["status"] != "pending_review":
                raise HTTPException(status_code=409,
                                    detail=f"当前状态 {row['status']} 不允许确认")

        claim_amount = float(row["claim_amount"] or 0)
        if req.approved_amount > claim_amount > 0:
            raise HTTPException(status_code=400, detail="核定金额不能超过索赔金额")

        decision = AdjusterDecision(
            action=req.action,
            decision=req.decision,
            approved_amount=req.approved_amount,
            modifications=req.modifications,
            adjuster_id=current_user["user_id"],
            comment=req.comment,
        )

        try:
            await adjudication_graph.ainvoke(
                Command(resume=decision.model_dump()),
                config=_config(adjudication_id),
            )
        except Exception as e:
            logger.error("adjudication.resume_failed",
                         adjudication_id=adjudication_id, error=str(e), exc_info=e)
            raise HTTPException(
                status_code=409,
                detail="核赔会话已失效（服务可能重启过），请重新发起预审后再确认。",
            )

    logger.info("adjudication.confirmed", adjudication_id=adjudication_id,
                adjuster=current_user["user_id"], decision=req.decision)
    return await get_adjudication(adjudication_id, current_user)
