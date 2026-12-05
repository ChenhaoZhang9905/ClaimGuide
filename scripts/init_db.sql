-- ============================================================
-- ClaimGuide 保险智能核保理赔平台 PostgreSQL 数据库初始化脚本
-- Docker 启动时自动执行（挂载到 /docker-entrypoint-initdb.d/）
-- ============================================================

-- 启用 UUID 自动生成扩展
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ============================================================
-- 用户与权限表
-- 角色：claimant（报案人/客户）、adjuster（核赔员）、
--       supervisor（理赔主管）、admin（管理员）
-- ============================================================
CREATE TABLE IF NOT EXISTS users (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    username        VARCHAR(64) NOT NULL,
    email           VARCHAR(128) NOT NULL,
    password_hash   VARCHAR(256) NOT NULL,
    role            VARCHAR(16) NOT NULL
                    CHECK (role IN ('claimant', 'adjuster', 'supervisor', 'admin')),
    org_id          UUID,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, email)
);
CREATE INDEX idx_users_tenant_id ON users (tenant_id);
CREATE INDEX idx_users_role ON users (role);
CREATE INDEX idx_users_org_id ON users (org_id);

-- ============================================================
-- 保险产品与条款表
-- ============================================================
CREATE TABLE IF NOT EXISTS policies (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    policy_no       VARCHAR(64) NOT NULL,              -- 条款/产品编号
    product_name    VARCHAR(256) NOT NULL,
    insurance_type  VARCHAR(32) NOT NULL
                    CHECK (insurance_type IN ('auto', 'accident', 'property')),
    version         VARCHAR(32) NOT NULL DEFAULT 'v1.0',
    effective_date  DATE NOT NULL,
    expiry_date     DATE,
    rule_config     JSONB NOT NULL DEFAULT '{}',       -- 保额/免赔额/赔付比例/时效规则
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, policy_no, version)
);
CREATE INDEX idx_policies_tenant_id ON policies (tenant_id);
CREATE INDEX idx_policies_insurance_type ON policies (insurance_type);

CREATE TABLE IF NOT EXISTS policy_clauses (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    policy_id       UUID REFERENCES policies(id) ON DELETE CASCADE,
    clause_no       VARCHAR(32) NOT NULL,              -- 条款号，如 2.1 / 3.2
    clause_type     VARCHAR(32) NOT NULL
                    CHECK (clause_type IN ('coverage', 'exclusion', 'definition', 'condition')),
    title           VARCHAR(256) NOT NULL,
    content         TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_policy_clauses_policy_id ON policy_clauses (policy_id);
CREATE INDEX idx_policy_clauses_type ON policy_clauses (clause_type);

-- ============================================================
-- 条款知识库待补充队列
-- ============================================================
CREATE TABLE IF NOT EXISTS knowledge_pending_queue (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    question        TEXT NOT NULL,
    asked_by        UUID REFERENCES users(id),
    policy_id       UUID REFERENCES policies(id),
    confidence      FLOAT NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'resolved', 'dismissed')),
    resolved_by     UUID REFERENCES users(id),
    resolved_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_knowledge_pending_queue_tenant_id ON knowledge_pending_queue (tenant_id);
CREATE INDEX idx_knowledge_pending_queue_status ON knowledge_pending_queue (status);

-- ============================================================
-- 理赔案件相关表
-- ============================================================
CREATE TABLE IF NOT EXISTS claim_cases (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    case_no         VARCHAR(64) NOT NULL,
    claimant_id     UUID REFERENCES users(id),
    policy_id       UUID REFERENCES policies(id),
    policy_no       VARCHAR(64),
    claim_type      VARCHAR(32) NOT NULL
                    CHECK (claim_type IN ('auto', 'accident', 'property')),
    incident_date   DATE,
    reported_at     TIMESTAMPTZ,
    claim_amount    NUMERIC(14, 2),
    description     TEXT,
    status          VARCHAR(24) NOT NULL DEFAULT 'reported'
                    CHECK (status IN ('reported', 'reviewing', 'pending_decision',
                                      'decided', 'closed')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, case_no)
);
CREATE INDEX idx_claim_cases_tenant_id ON claim_cases (tenant_id);
CREATE INDEX idx_claim_cases_claimant_id ON claim_cases (claimant_id);
CREATE INDEX idx_claim_cases_status ON claim_cases (status);

CREATE TABLE IF NOT EXISTS claim_case_files (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    case_id         UUID REFERENCES claim_cases(id) ON DELETE CASCADE,
    doc_type        VARCHAR(32) NOT NULL DEFAULT 'other'
                    CHECK (doc_type IN ('report', 'medical', 'invoice', 'police',
                                        'property_loss', 'other')),
    file_name       VARCHAR(256),
    minio_path      VARCHAR(512),
    local_path      VARCHAR(512),
    page_count      INT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_claim_case_files_case_id ON claim_case_files (case_id);

CREATE TABLE IF NOT EXISTS claim_reviews (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    case_id         UUID REFERENCES claim_cases(id) ON DELETE CASCADE,
    claimant_id     UUID REFERENCES users(id),
    case_file_path  VARCHAR(512) NOT NULL,
    structured_data JSONB,
    scores          JSONB,
    issues          JSONB,
    summary         JSONB,
    status          VARCHAR(16) NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    error_msg       TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_claim_reviews_tenant_id ON claim_reviews (tenant_id);
CREATE INDEX idx_claim_reviews_case_id ON claim_reviews (case_id);
CREATE INDEX idx_claim_reviews_claimant_id ON claim_reviews (claimant_id);
CREATE INDEX idx_claim_reviews_status ON claim_reviews (status);

-- ============================================================
-- 核赔决策相关表
-- ============================================================
CREATE TABLE IF NOT EXISTS claim_adjudications (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id           VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    case_id             UUID REFERENCES claim_cases(id) ON DELETE CASCADE,
    review_id           UUID UNIQUE REFERENCES claim_reviews(id) ON DELETE CASCADE,
    adjuster_id         UUID REFERENCES users(id),
    status              VARCHAR(24) NOT NULL DEFAULT 'processing'
                        CHECK (status IN ('processing', 'pending_review', 'published', 'failed')),
    decision            VARCHAR(24)
                        CHECK (decision IN ('pay', 'partial_pay', 'reject',
                                            'supplement', 'investigate')),
    ai_amount           NUMERIC(14, 2),
    approved_amount     NUMERIC(14, 2),
    pre_review_summary  JSONB,
    risk_flags          JSONB,
    final_result        JSONB,
    error_msg           TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_claim_adjudications_tenant_id ON claim_adjudications (tenant_id);
CREATE INDEX idx_claim_adjudications_case_id ON claim_adjudications (case_id);
CREATE INDEX idx_claim_adjudications_status ON claim_adjudications (status);

CREATE TABLE IF NOT EXISTS claim_adjudication_items (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    adjudication_id     UUID REFERENCES claim_adjudications(id) ON DELETE CASCADE,
    item_type           VARCHAR(16) NOT NULL
                        CHECK (item_type IN ('rule', 'clause', 'amount')),
    item_key            VARCHAR(128) NOT NULL,
    item_desc           TEXT,
    ai_score            INT,
    ai_opinion          TEXT,
    ai_evidence         TEXT,
    final_score         INT,
    reviewer_comment    TEXT,
    needs_review        BOOLEAN NOT NULL DEFAULT FALSE,
    ai_raw_result       JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_claim_adjudication_items_adjudication_id
    ON claim_adjudication_items (adjudication_id);
CREATE INDEX idx_claim_adjudication_items_needs_review
    ON claim_adjudication_items (needs_review);

-- ============================================================
-- 多 Agent Pipeline 运行记录（初审 → 核赔）
-- ============================================================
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
);
CREATE INDEX idx_pipeline_runs_tenant_status ON pipeline_runs (tenant_id, status);
CREATE INDEX idx_pipeline_runs_review_id ON pipeline_runs (review_id);
CREATE INDEX idx_pipeline_runs_adjudication_id ON pipeline_runs (adjudication_id);

-- ============================================================
-- 理赔引导相关表
-- ============================================================
CREATE TABLE IF NOT EXISTS guidance_checklist (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    claim_type      VARCHAR(32) NOT NULL DEFAULT 'general',
    stage           VARCHAR(32) NOT NULL,
    content         TEXT NOT NULL,
    required        BOOLEAN NOT NULL DEFAULT TRUE,
    tags            JSONB NOT NULL DEFAULT '[]',
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_guidance_checklist_tenant_id ON guidance_checklist (tenant_id);
CREATE INDEX idx_guidance_checklist_claim_type ON guidance_checklist (claim_type);
CREATE INDEX idx_guidance_checklist_stage ON guidance_checklist (stage);

CREATE TABLE IF NOT EXISTS guidance_sessions (
    id               UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id        VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    claimant_id      UUID REFERENCES users(id),
    session_id       VARCHAR(128) NOT NULL,
    thread_id        VARCHAR(128) NOT NULL UNIQUE,
    claim_type       VARCHAR(32) NOT NULL DEFAULT 'general',
    case_id          UUID REFERENCES claim_cases(id),
    claim_review_id  UUID REFERENCES claim_reviews(id),
    summary          TEXT,
    report           JSONB,
    overall_score    INT,
    status           VARCHAR(16) NOT NULL DEFAULT 'in_progress'
                     CHECK (status IN ('in_progress', 'finished')),
    finished_at      TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_guidance_sessions_tenant_id ON guidance_sessions (tenant_id);
CREATE INDEX idx_guidance_sessions_claimant_id ON guidance_sessions (claimant_id);
CREATE INDEX idx_guidance_sessions_session_id ON guidance_sessions (session_id);
CREATE INDEX idx_guidance_sessions_status ON guidance_sessions (status);

-- ============================================================
-- 问答会话表
-- ============================================================
CREATE TABLE IF NOT EXISTS qa_sessions (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id       VARCHAR(64) NOT NULL DEFAULT 'tenant_default',
    user_id         UUID REFERENCES users(id),
    thread_id       VARCHAR(128) NOT NULL UNIQUE,
    summary         TEXT,
    summary_version INT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_qa_sessions_tenant_id ON qa_sessions (tenant_id);
CREATE INDEX idx_qa_sessions_user_id ON qa_sessions (user_id);
CREATE INDEX idx_qa_sessions_thread_id ON qa_sessions (thread_id);

-- ============================================================
-- 自动更新 updated_at 触发器
-- ============================================================
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DO $$
DECLARE
    t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'users',
        'policies', 'claim_cases', 'claim_reviews',
        'claim_adjudications', 'claim_adjudication_items',
        'guidance_checklist', 'guidance_sessions', 'qa_sessions'
    ]
    LOOP
        EXECUTE format('
            CREATE TRIGGER trg_%s_updated_at
            BEFORE UPDATE ON %s
            FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
        ', t, t);
    END LOOP;
END;
$$;
