# ClaimGuide — 保险智能核保与理赔审核平台

> 面向财产险公司理赔中台的 AI 多智能体系统。
> 基于 **LangChain 1.2 + LangGraph 1.0 + FastAPI** 构建，主力大模型为 **DeepSeek-V3**。
> 四个垂直 Agent 覆盖「条款检索 → 案件初审 → 核赔决策 → 报案引导」的理赔全链路。

---

## 项目背景

中型财产险公司的理赔体系长期受四类问题制约：

| 场景 | 痛点 |
|------|------|
| 条款咨询 | 在售条款动辄数百页、监管新规频繁修订，核赔员翻 PDF 找依据耗时且口径不一 |
| 案件初审 | 材料齐全性、责任认定、金额合理性高度依赖资深核赔员经验，标准难以统一 |
| 核赔决策 | 每案必须人工审核，旺季案件积压、时效投诉频发 |
| 报案引导 | 电话/在线坐席人力有限，无法 7×24 覆盖，材料反复补交 |

ClaimGuide 将四类业务分别封装为独立 Agent，并为每类任务选择匹配的 LangGraph 运行范式：**流式分支图、后台异步任务图、interrupt/resume 人机共决图、跨轮阶段状态机图**。

---

## 四大核心 Agent

| Agent | 业务能力 | 核心技术范式 |
|-------|---------|------------|
| **条款知识问答（QA）** | 基于条款知识库的 RAG 问答，答案附条款出处 | 混合检索（BGE-M3 dense+sparse）+ Reranker 精排 + HyDE / Multi-Query + SSE |
| **案件智能审核（Claim Review）** | 上传案件材料，异步生成六维初审报告 | 202 Accepted + 后台任务图 + 六维并行评分 + 轮询 |
| **核赔决策（Adjudication）** | 规则轨 / 条款匹配轨 / 金额核算轨三轨预审，核赔员终审 | `interrupt()` / `Command(resume)` + PostgreSQL Checkpointer 人机共决 |
| **智能理赔引导（Guidance）** | 多轮引导报案人补齐信息与单证，生成案件报告 | 五阶段状态机 + 跨轮检查点 + 流式对话 |

四个 Agent 之上由 **Orchestrator 编排层**统一做意图路由与多 Agent Pipeline 串联。

---

## 四个状态图，四种生命周期

这是本项目最核心的架构设计：不是把四个业务塞进同一张图，而是按任务的时间特征分别选型。

| Agent | 生命周期 | 关键实现 |
|-------|---------|---------|
| QA | 单请求内流式完成 | 3 处条件分支：Query 类型 → 检索置信度 → Web 搜索出口 |
| Claim Review | 请求返回 202，后台继续跑 | `asyncio.create_task` + Task 强引用防 GC + `done_callback` 异常落库 + processing 超时兜底 |
| Adjudication | 挂起等待人工，跨请求恢复 | `interrupt()` 冻结图状态 → 核赔员确认 → `Command(resume=...)` 从断点续跑 |
| Guidance | 跨多轮对话推进阶段 | PostgreSQL Checkpointer + `thread_id` 增量续跑，阶段推进由状态机控制 |

> **为什么核赔必须 HitL**：监管要求核赔决定由人工复核并签章，AI 只能给出建议。
> 模型不直接动用赔款，`interrupt/resume` 是合规设计而非技术演示。

---

## 技术栈

| 层面 | 选型 |
|------|------|
| 开发语言 | Python 3.11 |
| Web 框架 | FastAPI + SSE-Starlette |
| Agent 框架 | LangChain 1.2 + LangGraph 1.0（StateGraph） |
| 主力大模型 | DeepSeek-V3（OpenAI 兼容接口） |
| 向量数据库 | Milvus 2.4（dense + sparse 混合检索） |
| 关系数据库 | PostgreSQL 15 + SQLAlchemy 2.0（全异步） |
| 对象存储 | MinIO（Milvus 内部依赖） |
| 嵌入模型 | BGE-M3（进程内，dense + sparse 双输出） |
| 精排模型 | BGE-Reranker-large（进程内） |
| Query 分类 | MiniLM-L6-v2 微调（general / specialized） |
| 前端 | Vue3 + TypeScript + Element Plus + Pinia |
| 可观测性 | 结构化日志（事件名 + 键值对） |

> BGE-M3、BGE-Reranker、MiniLM 三个本地模型均为进程内调用，启动时并行预热，无需单独部署推理服务。

---

## 系统架构

```
┌─────────────────────────────────────────────────┐
│              前端层   Vue3 SPA (:3000)            │
│   条款问答 / 案件审核 / 核赔工作台 / 理赔引导        │
└────────────────────┬────────────────────────────┘
                     │ HTTP / SSE
┌────────────────────▼────────────────────────────┐
│            API 层   FastAPI (:8000)              │
│          JWT 鉴权 / SSE 流式 / 文件上传            │
└────────────────────┬────────────────────────────┘
                     │
┌────────────────────▼────────────────────────────┐
│          编排层   Orchestrator                   │
│    MiniLM 意图识别 → 单 Agent 路由 / Pipeline     │
└──────┬───────────┬───────────┬───────────┬──────┘
       │           │           │           │
  ┌────▼───┐  ┌───▼──────┐  ┌──▼────────┐  ┌▼──────────┐
  │  QA    │  │  Claim   │  │Adjudication│  │ Guidance  │  ← LangGraph StateGraph × 4
  │ Agent  │  │  Review  │  │   Agent    │  │  Agent    │
  └────────┘  └──────────┘  └────────────┘  └───────────┘
                       公共层
       ├── LLM Factory（DeepSeek API 统一封装 + 实例缓存）
       ├── BGE-M3 / BGE-Reranker / MiniLM / PG Checkpointer
       └── MCP Server（条款知识库检索 + Web 搜索）
                     │
┌────────────────────▼────────────────────────────┐
│      数据层   PostgreSQL · Milvus · MinIO        │
└─────────────────────────────────────────────────┘
```

---

## 环境要求

- Python **3.11**
- Conda（推荐用于环境隔离）
- Docker & Docker Compose
- DeepSeek API Key

---

## 快速开始

### 1. 创建环境

```bash
conda create -n claimguide python=3.11 -y
conda activate claimguide
pip install -r requirements.txt
```

### 2. 配置环境变量

```bash
cp .env.example .env.local
```

打开 `.env.local`，填写必填项：

```ini
DB_USER=your_db_user
DB_PASSWORD=your_db_password
DB_NAME=claimguide
DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxx
JWT_SECRET_KEY=any-random-secret-string
```

### 3. 启动基础设施

```bash
docker compose --env-file .env.local up -d
```

首次启动会自动执行 `scripts/init_db.sql` 建表。

### 4. 初始化数据

```bash
python scripts/init_milvus.py        # 创建 Milvus Collection
python scripts/seed_data.py          # 写入测试账号
python scripts/seed_claim_data.py    # 写入示例保单、条款、案件与审核报告
python scripts/build_knowledge_base.py \
    --file samples/policy_auto_sample.md \
    --policy-id 11111111-1111-1111-1111-111111111111
```

### 5. 启动后端

```bash
# 项目根目录执行
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

### 6. 启动前端

```bash
cd frontend
npm install
npm run dev
```

---

## 服务端口

| 服务 | 端口 | 说明 |
|------|------|------|
| FastAPI 后端 | **8000** | REST + SSE，`/docs` 查看 Swagger |
| Vue3 前端 | **3000** | 报案人 / 核赔员 / 主管 / 管理员界面 |
| PostgreSQL | **5433** | 宿主机 5432 已占用，隔离到 5433 |
| Milvus | **19531** | 宿主机 19530 已占用 |
| etcd / MinIO | 内部 | 仅供 Milvus 使用，不对外暴露 |

> 所有连接配置统一从 `.env.local` 读取，禁止硬编码。

---

## 访问地址 & 测试账号

| 地址 | 说明 |
|------|------|
| http://localhost:3000 | 前端应用 |
| http://localhost:8000/docs | FastAPI 接口文档 |

| 角色 | 账号 | 密码 |
|------|------|------|
| 管理员 admin | admin@claimguide.local | Admin@123456 |
| 核赔员 adjuster | adjuster01@claimguide.local | Adjuster@123456 |
| 主管 supervisor | supervisor01@claimguide.local | Supervisor@123456 |
| 报案人 claimant | claimant01@claimguide.local | Claimant@123456 |
| 报案人 claimant | claimant02@claimguide.local | Claimant@123456 |

角色约定：`claimant` 为外部报案人；`adjuster` / `supervisor` / `admin` 为内部员工，可进入核赔工作台与知识库运营页。

---

## 目录结构

```
ClaimGuide/
├── backend/
│   ├── main.py                  # FastAPI 入口 & lifespan（模型预热 + DB 迁移）
│   ├── config.py                # pydantic-settings 配置（从 .env.local 读取）
│   ├── dependencies.py          # JWT 鉴权依赖注入
│   ├── api/v1/                  # 路由：auth / qa / claims / adjudications / guidance / pipelines / chat
│   ├── agents/                  # 四大 Agent
│   │   ├── qa/                  # graph.py / nodes.py / state.py / prompts.py
│   │   ├── claim_review/
│   │   ├── adjudication/
│   │   └── guidance/
│   ├── core/
│   │   ├── llm_factory.py       # LLM 统一工厂（DeepSeek via OpenAI 兼容接口）
│   │   ├── orchestrator.py      # 编排器（意图路由 + Pipeline）
│   │   ├── knowledge_base.py    # BGE-M3 混合检索
│   │   ├── reranker.py          # BGE-Reranker 精排
│   │   ├── query_classifier.py  # MiniLM Query 分类
│   │   ├── memory.py            # Checkpointer 与对话记忆管理
│   │   └── retry.py             # 三层兜底重试
│   ├── db/migrations.py         # 启动时自动执行的幂等 DDL 补丁
│   └── mcp/                     # MCP Server（知识库检索 + Web 搜索）
├── frontend/src/
│   ├── views/                   # qa / claims / adjudications / guidance / knowledge
│   ├── api/                     # HTTP 客户端封装
│   └── stores/                  # Pinia 状态管理
├── samples/                     # 条款样例文档
├── scripts/
│   ├── init_milvus.py           # 初始化向量集合
│   ├── seed_data.py             # 填充测试账号
│   ├── seed_claim_data.py       # 填充示例保单 / 案件 / 审核报告
│   ├── build_knowledge_base.py  # 导入条款文档到 Milvus
│   ├── export_milvus.py         # 导出向量集合（移植用）
│   ├── import_milvus.py         # 导入向量集合（移植用）
│   └── generate_classifier_data.py  # 生成 Query 分类器训练数据
├── docs/
│   ├── ClaimGuide_全链路流程图与设计说明.md
│   ├── 项目逻辑总览.md
│   ├── ClaimGuide_本地运行记录.md
│   ├── ClaimGuide_面试问答手册.md
│   └── ClaimGuide_移植部署指南.md
├── requirements.txt
├── requirements.lock.txt
├── docker-compose.yml
└── .env.example
```

---

## 知识库导入

首次使用或条款更新后，需要重新导入知识库：

```bash
# 重建 Milvus Collection（schema 变更后执行）
python scripts/init_milvus.py

# 导入条款文档（支持 PDF / Markdown）
python scripts/build_knowledge_base.py \
    --file samples/policy_auto_sample.md \
    --policy-id <policies 表中的 UUID> \
    --version 2026

# 更新同一份文档时传入上次输出的 document-id，脚本会先删旧 chunk 再写入
```

建库链路：文档加载 → 按标题层级分块 → Contextual RAG 上下文增强 → BGE-M3 双向量嵌入 → Milvus upsert。
上下文增强可用 `--no-context` 关闭，以节省模型调用。

---

## 案件审核与核赔流程

```
报案人上传案件材料
      │
      ▼
POST /api/v1/claims/upload  →  202 + review_id
      │                        （后台六维并行评分）
      ▼
前端轮询 GET /api/v1/claims/reviews/{review_id}
      │
      ▼
核赔员发起预审 POST /api/v1/adjudications
      │
      ▼
三轨并行：规则轨（零 LLM）/ 条款匹配轨 / 金额核算轨
      │
      ▼
interrupt() 挂起 → pending_review
      │
      ▼
核赔员确认（approve / modify）
      │
      ▼
Command(resume=...) 续跑 → 重算金额 → 发布赔付决定
```

### 一键全流程（Pipeline）

上传时勾选「自动进入核赔」，或直接调用：

```
POST /api/v1/pipelines/claim-process
  multipart: file, claim_type, policy_no, claim_amount
      │
      ▼
202 + pipeline_id / review_id / case_id
      │                 （后台自动跑「初审 → 核赔预审」）
      ▼
GET /api/v1/pipelines/{pipeline_id} 轮询
      │
      ▼
awaiting_review（核赔单 pending_review）
      │
      ▼
核赔员 confirm → Pipeline 置 published
```

Pipeline 不替人做决定：它只把 AI 能做的两步串起来，终点是人工确认点。

六维评估权重（代码统一定义，不交模型猜测）：

| 维度 | 权重 |
|------|------|
| 材料完整性 | 0.25 |
| 条款适用性 | 0.25 |
| 责任认定合理性 | 0.20 |
| 金额合理性 | 0.15 |
| 材料一致性 | 0.10 |
| 时效合规 | 0.05 |

---

## 容错机制

系统内置三层兜底，任何情况下用户都能拿到响应：

| 层级 | 触发条件 | 处理方式 |
|------|---------|---------|
| 第一层：自动重试 | 网络抖动 / LLM 超时 | 间隔 1s / 3s 重试，最多 2 次 |
| 第二层：Agent 降级 | 重试后仍失败 | 问答直答 / 审核单维降为 50 分并标记人工复核 / 核赔单轨失败降级为空结果 |
| 第三层：系统兜底 | 所有降级均失败 | 友好提示 + 已完成结果持久化 + 错误落库 |

---

## 常见问题

**Q: 后端启动报 `extra inputs are not permitted`**

`.env.local` 中保留旧字段没有问题，`config.py` 已设置 `extra = "ignore"` 自动忽略。

**Q: 启动后接口报 `relation "policies" does not exist`**

`scripts/init_db.sql` 只在空数据卷首次启动时执行。旧数据卷需要重建：

```bash
docker compose down -v          # 注意：会清空本地开发数据
docker compose --env-file .env.local up -d
```

或手动执行 `psql -f scripts/init_db.sql`。生产环境请使用正式迁移工具。

**Q: Milvus 连接超时**

确认 etcd、minio、milvus 容器均已 healthy：

```bash
docker compose ps
```

**Q: 核赔单确认后报「找不到挂起状态」**

默认使用 PostgreSQL checkpointer（`langgraph-checkpoint-postgres`），断点写入 `checkpoints` 表，后端重启后可继续 `resume`。
只有设置 `CHECKPOINTER_BACKEND=memory` 或数据库不可用时才会回退进程内存储，此时重启会丢失挂起状态。

**Q: 案件审核一直显示"审核中"**

审核为后台异步任务，刷新页面可获取最新状态；超过 10 分钟未完成会自动标记为 `failed`，可重新提交。

**Q: 条款问答没有流式效果**

QA 的 SSE 接口直连 `http://localhost:8000`，不经过 Vite proxy，属于正常设计。

---
后续会继续完善

---

## 说明

本项目用于学习与作品展示，示例保单、案件与测试账号均为虚构数据。
