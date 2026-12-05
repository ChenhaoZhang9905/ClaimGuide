# backend/db/migrations.py
# 启动时自动执行的 Schema 补丁（全部幂等，可重复运行）。
# 规则：
#   - 只写 ADD COLUMN IF NOT EXISTS / CREATE INDEX IF NOT EXISTS 等幂等 DDL
#   - 禁止写 DROP / TRUNCATE 等破坏性变更
#   - 首次部署请先执行 scripts/init_db.sql 建表

from sqlalchemy import text

from backend.core.logger import get_logger
from backend.dependencies import AsyncSessionLocal

logger = get_logger(__name__)

# 所有需要补丁的 DDL，按时间顺序追加；SQL 必须幂等（IF NOT EXISTS）
_MIGRATIONS: list[tuple[str, str]] = [
    (
        "claim_adjudications.error_msg",
        "ALTER TABLE claim_adjudications ADD COLUMN IF NOT EXISTS error_msg TEXT",
    ),
    (
        "idx_claim_reviews_claimant_created",
        "CREATE INDEX IF NOT EXISTS idx_claim_reviews_claimant_created "
        "ON claim_reviews (claimant_id, created_at DESC)",
    ),
    (
        "idx_claim_cases_tenant_created",
        "CREATE INDEX IF NOT EXISTS idx_claim_cases_tenant_created "
        "ON claim_cases (tenant_id, created_at DESC)",
    ),
    (
        "idx_claim_adjudications_tenant_status",
        "CREATE INDEX IF NOT EXISTS idx_claim_adjudications_tenant_status "
        "ON claim_adjudications (tenant_id, status)",
    ),
    (
        "idx_guidance_sessions_claimant_created",
        "CREATE INDEX IF NOT EXISTS idx_guidance_sessions_claimant_created "
        "ON guidance_sessions (claimant_id, created_at DESC)",
    ),
    (
        "idx_knowledge_pending_status",
        "CREATE INDEX IF NOT EXISTS idx_knowledge_pending_status "
        "ON knowledge_pending_queue (tenant_id, status)",
    ),
    (
        "knowledge_pending_queue.answer",
        "ALTER TABLE knowledge_pending_queue ADD COLUMN IF NOT EXISTS answer TEXT",
    ),
    (
        "knowledge_pending_queue.knowledge_chunk_id",
        "ALTER TABLE knowledge_pending_queue "
        "ADD COLUMN IF NOT EXISTS knowledge_chunk_id VARCHAR(64)",
    ),
    (
        "pipeline_runs.table",
        """
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
            claimant_id     UUID REFERENCES users(id),
            case_id         UUID REFERENCES claim_cases(id) ON DELETE CASCADE,
            review_id       UUID REFERENCES claim_reviews(id) ON DELETE CASCADE,
            adjudication_id UUID REFERENCES claim_adjudications(id) ON DELETE SET NULL,
            status          VARCHAR(24) NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'awaiting_review', 'published', 'failed')),
            current_step    VARCHAR(24) NOT NULL DEFAULT 'review'
                            CHECK (current_step IN ('review', 'adjudication', 'done')),
            error_msg       TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
    ),
    (
        "idx_pipeline_runs_tenant_status",
        "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_tenant_status "
        "ON pipeline_runs (tenant_id, status)",
    ),
    (
        "idx_pipeline_runs_review_id",
        "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_review_id "
        "ON pipeline_runs (review_id)",
    ),
    (
        "idx_pipeline_runs_adjudication_id",
        "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_adjudication_id "
        "ON pipeline_runs (adjudication_id)",
    ),
]


async def run_migrations() -> None:
    """
    在应用启动时执行所有 Schema 补丁。
    单条失败只记录警告，不阻断启动流程。
    """
    async with AsyncSessionLocal() as session:
        for desc, sql in _MIGRATIONS:
            try:
                await session.execute(text(sql))
                await session.commit()
                logger.debug("db.migration_applied", column=desc)
            except Exception as e:
                await session.rollback()
                err = str(e)
                if "already exists" not in err:
                    logger.warning("db.migration_failed", column=desc, error=err)

    logger.info("db.migrations_done", count=len(_MIGRATIONS))
