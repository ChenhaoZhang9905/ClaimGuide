# backend/core/pipeline.py
# 「初审 → 核赔」Pipeline 执行服务。
# 负责：跑 Orchestrator 的 claim_process、把进度写进 pipeline_runs、清理临时文件。

import os

from sqlalchemy import text

from backend.core.logger import get_logger
from backend.core.orchestrator import AgentRequest, AgentType, get_orchestrator
from backend.dependencies import AsyncSessionLocal

logger = get_logger(__name__)


async def _update_run(pipeline_id: str, **fields) -> None:
    """只允许更新固定字段，避免动态 SQL 注入。"""
    allowed = {"status", "current_step", "adjudication_id", "error_msg"}
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    sets = ", ".join(f"{k} = :{k}" for k in data)
    data["pipeline_id"] = pipeline_id
    async with AsyncSessionLocal() as session:
        await session.execute(
            text(f"UPDATE pipeline_runs SET {sets}, updated_at = NOW() WHERE id = :pipeline_id"),
            data,
        )
        await session.commit()


async def _mark_review_failed(review_id: str, error_msg: str) -> None:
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


async def _load_state(pipeline_id: str):
    async with AsyncSessionLocal() as session:
        return (await session.execute(
            text("""
                SELECT p.review_id, p.case_id,
                       r.status       AS review_status,
                       a.id           AS adj_id,
                       a.status       AS adj_status,
                       a.error_msg    AS adj_error
                FROM pipeline_runs p
                LEFT JOIN claim_reviews r ON r.id = p.review_id
                LEFT JOIN claim_adjudications a ON a.review_id = p.review_id
                WHERE p.id = :pipeline_id
            """),
            {"pipeline_id": pipeline_id},
        )).mappings().fetchone()


async def run_claim_pipeline(pipeline_id: str, review_id: str, case_id: str,
                             local_path: str, tenant_id: str, claimant_id: str) -> None:
    """后台执行「案件初审 → 核赔预审」，停在 pending_review。"""
    try:
        orchestrator = get_orchestrator()
        request = AgentRequest(
            user_id=claimant_id,
            tenant_id=tenant_id,
            session_id=f"pipeline_{pipeline_id}",
            agent_type=AgentType.CLAIM_REVIEW,
            user_message="执行案件初审并进入核赔预审",
            pipeline_mode=True,
            context={
                "pipeline_key": "claim_process",
                "local_path": local_path,
                "review_id": review_id,
                "case_id": case_id,
                "claimant_id": claimant_id,
                "tenant_id": tenant_id,
            },
        )
        await orchestrator.handle(request)

        state = await _load_state(pipeline_id)
        if not state:
            logger.warning("pipeline.run_missing", pipeline_id=pipeline_id)
            return

        if state["review_status"] != "done":
            await _mark_review_failed(review_id, "Pipeline 初审阶段未完成")
            await _update_run(pipeline_id, status="failed", current_step="review",
                              error_msg="案件初审未完成，请查看初审报告或重试")
            return

        if not state["adj_id"]:
            await _update_run(pipeline_id, status="failed", current_step="adjudication",
                              error_msg="核赔预审未创建")
            return

        if state["adj_status"] == "pending_review":
            await _update_run(pipeline_id, status="awaiting_review",
                              current_step="adjudication",
                              adjudication_id=state["adj_id"])
            logger.info("pipeline.awaiting_review", pipeline_id=pipeline_id,
                        adjudication_id=state["adj_id"])
            return

        if state["adj_status"] == "published":
            await _update_run(pipeline_id, status="published", current_step="done",
                              adjudication_id=state["adj_id"])
            return

        await _update_run(pipeline_id, status="failed", current_step="adjudication",
                          adjudication_id=state["adj_id"],
                          error_msg=state["adj_error"] or "核赔预审失败")
    except Exception as e:
        logger.error("pipeline.run_failed", pipeline_id=pipeline_id,
                     error=str(e), exc_info=True)
        await _update_run(pipeline_id, status="failed", error_msg=str(e)[:1000])
    finally:
        try:
            if local_path and os.path.exists(local_path):
                os.remove(local_path)
        except OSError:
            pass
