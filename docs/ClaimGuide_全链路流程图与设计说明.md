# ClaimGuide 全链路流程图与设计说明

> **口径说明**：本文以 `backend/` 实际代码为准，不以 README 或早期设计稿为准。
> 设计与实现不一致的地方统一收敛到 [§9 实现偏差清单](#9-实现偏差清单)，不在正文里反复解释。
>
> 适用读者：需要接手、答辩或面试讲清这个项目的人。
> 阅读顺序建议：§0 速览 → §1 全局 → 按链路读 §3–§6 → §9 偏差 → §12 Pipeline 方案。
>
> 最后更新：2026-11-19 ｜ 对应代码：`backend/` 当前工作区版本

---

## 目录

| 章节 | 内容 |
|---|---|
| [§0](#0-一页速览) | 五层结构、四条链路、关键数字 |
| [§1](#1-全局架构) | 全局架构图、三条入口、依赖端口 |
| [§2](#2-请求入口与路由) | 统一入口路由、标签映射、规则前置 |
| [§3](#3-条款问答链路) | 10 节点图、四层分类、检索参数、记忆 |
| [§4](#4-案件初审链路) | 时序图、八节点表、六维权重、状态机 |
| [§5](#5-核赔决策链路) | 时序图、三轨、决策树、确认校验 |
| [§6](#6-理赔引导链路) | 五阶段状态机、七节点、轮数约束 |
| [§7](#7-跨-agent-联动) | 已实现/未实现联动、Pipeline 现状、context 契约 |
| [§8](#8-数据模型) | ER 图、表职责、状态迁移、thread_id |
| [§9](#9-实现偏差清单) | 8 项实现偏差（3 项已修复） |
| [§10](#10-接口清单) | 全部 REST 接口与权限 |
| [§11](#11-降级与容错矩阵) | 三层兜底、单点降级 |
| [§12](#12-附pipeline-打通方案) | Pipeline 定义、四个问题、改动清单、验收标准 |

---

## 0. 一页速览

### 0.1 五层结构

| 层 | 目录 | 职责 | 关键文件 |
|---|---|---|---|
| 前端层 | `frontend/src` | 页面、路由守卫、SSE 消费、轮询 | `router/index.ts`、`api/*.ts` |
| 接口层 | `backend/api/v1` | JWT、参数校验、SSE、文件上传、后台任务 | `qa.py` `claims.py` `adjudications.py` `guidance.py` `unified_chat.py` |
| 编排层 | `backend/core/orchestrator.py` | 意图路由、单 Agent 分发、Pipeline 串联 | `Orchestrator` |
| Agent 层 | `backend/agents` | 四张 LangGraph 状态图 | `{qa,claim_review,adjudication,guidance}/` |
| 公共层 | `backend/core` + `backend/mcp` | LLM、检索、精排、记忆、重试、日志、MCP | `llm_factory.py` `knowledge_base.py` `reranker.py` `memory.py` `retry.py` |

### 0.2 四条链路一句话

| 链路 | 生命周期 | 对外形态 | 核心机制 |
|---|---|---|---|
| 条款问答 | 单请求内完成 | SSE 流式 | 3 处条件分支 + 混合检索 + 精排阈值 0.75 |
| 案件初审 | 后台异步任务 | 202 + 轮询 | 八节点直线图 + 六维并行评分 |
| 核赔决策 | 跨请求挂起 | 202 + 确认接口 | 三轨并行 + `interrupt()` / `Command(resume)` |
| 理赔引导 | 跨多轮对话 | SSE 流式 | 五阶段状态机 + 轮数上下限 |

### 0.3 关键数字

| 项 | 值 | 出处 |
|---|---|---|
| 四张图节点数 | 10 / 8 / 9 / 7 | 各 `graph.py` |
| 问答高置信阈值 | Top-1 ≥ 0.75 | `qa/nodes.py:467` |
| 六维权重和 | 1.00 | `claim_review/nodes.py:24` |
| 核赔硬规则数 | 6 条 | `adjudication/nodes.py:235` |
| 引导最大轮数 | 30 | `guidance/nodes.py:36` |
| 单案件初审耗时 | 30–60s | 实测区间，README 标注 45s |

---

## 1. 全局架构

```mermaid
flowchart TB
    subgraph ENTRY["① 入口"]
        E1["统一 AI 助手<br/>POST /api/v1/chat/stream"]
        E2["四个业务页面<br/>qa / claims / adjudications / guidance"]
        E3["MCP Server<br/>/mcp/kb · /mcp/web-search"]
    end

    subgraph API["② 接入层 FastAPI :8000"]
        A1["JWT 鉴权"]
        A2["SSE 流式"]
        A3["文件上传 · 20MB · 仅 PDF"]
        A4["202 异步任务"]
    end

    subgraph ROUTE["③ 路由层"]
        R1["规则前置拦截<br/>问候 / 身份 / 功能 / 时间"]
        R2["LLM 意图分类<br/>6 个标签"]
        R3{"执行模式"}
    end

    subgraph AGENTS["④ Agent 层 LangGraph StateGraph × 4"]
        G1["条款问答<br/>10 节点 · 3 分支"]
        G2["案件审核<br/>8 节点 · 无分支"]
        G3["核赔决策<br/>9 节点 · 1 interrupt"]
        G4["理赔引导<br/>7 节点 · 状态机"]
    end

    subgraph COMMON["⑤ 公共层"]
        C1["LLM Factory<br/>DeepSeek-V3"]
        C2["BGE-M3 / BGE-Reranker / MiniLM"]
        C3["PG Checkpointer"]
        C4["三层重试"]
    end

    subgraph DATA["⑥ 数据层"]
        D1[("PostgreSQL")]
        D2[("Milvus")]
        D3["本地临时文件"]
    end

    E1 --> A1
    E2 --> A1
    E3 -.->|工具调用| C2
    A1 --> R1
    R1 -->|未命中| R2
    R1 -->|命中| R3
    R2 --> R3
    R3 -->|SINGLE| AGENTS
    R3 -->|PIPELINE| AGENTS
    R3 -->|CLARIFY| E1
    AGENTS --> COMMON
    AGENTS --> DATA
```

### 1.1 三条入口的边界

| 入口 | 路径 | 能做什么 | 不能做什么 |
|---|---|---|---|
| 统一 AI 助手 | `POST /api/v1/chat/stream` | 条款问答（真流式执行）；其余三类只返回引导卡或流程卡 | 不执行文件上传、不直接跑案件图 |
| 业务页面 | `/qa` `/claims` `/adjudications` `/guidance` | 各业务完整流程 | — |
| MCP Server | `/mcp/kb` `/mcp/web-search` | 供 Agent 内部当工具调用，也可被外部客户端调用 | 不对外暴露业务写操作 |

> 统一入口不执行上传类任务是**设计约束**：聊天协议里塞不进 multipart 文件流。命中 `claim_review` / `adjudication` / `guidance` 时，只回一张带 `action_url` 的卡片，由前端跳页。

### 1.2 依赖服务与端口

| 服务 | 端口 | 用途 |
|---|---|---|
| FastAPI | 8000 | REST + SSE + Swagger |
| Vue3 Dev | 3000 | 前端 |
| PostgreSQL | 5433 | 业务数据（宿主机 5432 被占用） |
| Milvus | 19531 | 条款向量（宿主机 19530 被占用） |
| etcd / MinIO | 内部 | Milvus 依赖，不对外暴露 |

---

## 2. 请求入口与路由

### 2.1 统一入口的路由流程

```mermaid
flowchart TD
    S["用户输入"] --> P{"_pre_filter 规则命中?"}
    P -->|问候 / 感谢 / 告别 / 身份 / 功能| Z["零 token 直答<br/>直接 SSE 返回"]
    P -->|未命中| L["_llm_route<br/>DeepSeek 输出 JSON 标签"]
    L --> Q{"label"}
    Q -->|qa| QA["_stream_qa_agent<br/>真流式执行"]
    Q -->|claim_review / adjudication / guidance| CARD["返回引导卡<br/>前端跳对应页面"]
    Q -->|multi_agent| PLAN["返回 pipeline_plan 卡片<br/>不执行"]
    Q -->|clarify| ASK["返回澄清问题"]
    Q -->|解析失败 / 异常| FALLBACK["降级到 qa"]
    FALLBACK --> QA
```

### 2.2 标签到执行模式的映射

| label | AgentType | 执行模式 | 实际行为 |
|---|---|---|---|
| `qa` | QA | SINGLE | 真执行，SSE 逐 token |
| `claim_review` | CLAIM_REVIEW | SINGLE | 只回卡片，跳 `/claims` |
| `adjudication` | ADJUDICATION | SINGLE | 只回卡片，跳 `/adjudications` |
| `guidance` | GUIDANCE | SINGLE | 只回卡片，跳 `/guidance` |
| `multi_agent` | CLAIM_REVIEW | PIPELINE | 只回 `pipeline_plan` 卡片，**不调用 Orchestrator** |
| `clarify` | QA | CLARIFY | 返回追问话术 |

### 2.3 规则前置拦截

`_pre_filter()` 只处理五类，全部零 token：

| 类型 | 判定方式 | 返回 |
|---|---|---|
| 问候 | 精确词表（你好 / hi / 在吗…） | 欢迎语 + 功能清单 |
| 感谢 | 精确词表 | 简短回应 |
| 告别 | 精确词表 | 结束语 |
| 身份 | 正则（你是谁 / 你是什么模型…） | 自我介绍 |
| 功能 | 正则（你能做什么 / 怎么用…） | 功能清单 |

> 设计意图：元问题不该消耗一次意图分类调用。命中率不高，但成本为零。

---

## 3. 条款问答链路

### 3.1 图结构

```mermaid
flowchart TD
    START(["START"]) --> CQ["classify_query<br/>四层分类"]
    CQ -->|GENERAL| GG["generate_general"]
    CQ -->|GENERAL_WEB| WS["web_search"]
    CQ -->|PRECISE| RT["retrieve<br/>混合检索 + 精排"]
    CQ -->|VAGUE| HY["hyde_generate"]
    CQ -->|BROAD| MQ["multi_query_rewrite"]
    HY --> RT
    MQ --> RT

    RT --> CONF{"Top-1 ≥ 0.75 ?"}
    CONF -->|是| RAG["generate_rag<br/>强制附条款出处"]
    CONF -->|否 + 允许联网| WS
    CONF -->|否 + 不联网| GD["generate_direct"]

    WS --> WQ{"query_type == GENERAL ?"}
    WQ -->|是| GG
    WQ -->|否| GD

    RAG --> SM["save_memory"]
    GG --> SM
    GD --> EP["enqueue_pending<br/>低置信入待办队列"]
    EP --> SM
    SM --> END(["END"])
```

### 3.2 节点表

| # | 节点 | 职责 | 主要产出 | 失败处理 |
|---|---|---|---|---|
| 1 | `classify_query` | 四层分类 + 加载历史摘要 + 识别联网指令 | `query_type` `existing_summary` `enable_web_search` | 分类异常降级 PRECISE |
| 2 | `hyde_generate` | VAGUE 分支生成假设条款片段 | `hyde_document` | 失败退回原 query |
| 3 | `multi_query_rewrite` | BROAD 分支拆子查询，最多 3 条 | `rewritten_queries` | 失败退回原 query |
| 4 | `retrieve` | BGE-M3 双向量 + Milvus 过滤 + Reranker | `ranked_chunks` `confidence` `is_high_confidence` | 空结果 → 置信度 0 |
| 5 | `generate_rag` | 基于 Top-K 片段生成，强制条款号/页码 | `answer` `sources` `answer_mode=rag` | 走重试，仍失败转直答 |
| 6 | `web_search` | 调 Web Search MCP，最多 3 条 | `web_search_results` | 返回空列表，不中断 |
| 7 | `generate_direct` | 低置信直答；有联网结果则注入 | `answer` `answer_mode=web_augmented/llm_direct` | 追加“暂无条款依据”提示 |
| 8 | `generate_general` | 通用保险常识，不检索 | `answer` `answer_mode=general/web_augmented` | 同上 |
| 9 | `enqueue_pending` | 低置信问题写 `knowledge_pending_queue` | 副作用 | 静默失败 |
| 10 | `save_memory` | 摘要压缩 + 写 `qa_sessions` | 副作用 | 静默失败 |

### 3.3 四层分类

| 层 | 手段 | 触发条件 | 成本 |
|---|---|---|---|
| 0a | 规则：问候 / 时间 / 身份 | 精确词表或关键词 | 0 |
| 0b | 规则：条款/理赔关键词 | 命中“条款、保单、免赔额、定损、报案…” | 0 |
| 1 | MiniLM 二分类 | 0a/0b 都未命中 | 本地 CPU 推理 |
| 2 | LLM 校正检索策略 | 规则判为 VAGUE/BROAD 且问题 ≥ 18 字 | 1 次 LLM |

检索策略判定：问题 ≤ 6 字且含模糊词 → `VAGUE`；含宽泛词 → `BROAD`；其余 `PRECISE`。

### 3.4 检索参数

| 策略 | 召回数 | 说明 |
|---|---|---|
| PRECISE | Top-8 | 原 query 直接检索 |
| VAGUE | Top-10 | 用 HyDE 假设文档向量替代原 query |
| BROAD | 每子查询 Top-4 | 最多 3 子查询，合并去重后精排 |

- 过滤条件：`tenant_id` 必带，`policy_id` 可选（限定条款版本）。
- 置信度取精排 Top-1 分数，`≥ 0.75` 才允许走 RAG 引用生成。
- 低置信 + 允许联网 → 先搜监管新规，再让 LLM 带网页上下文回答。

### 3.5 记忆与摘要

| 项 | 规则 |
|---|---|
| `thread_id` | `user_{user_id}_session_{session_id}` |
| 短期记忆 | PostgreSQL checkpointer（不可用时回退 MemorySaver） |
| 进入 prompt 的窗口 | 最近 10 条消息 |
| 摘要触发 | 对话轮数 ≥ 10 |
| 摘要落库 | `qa_sessions.summary`，`ON CONFLICT` 递增 `summary_version` |

> 注意：摘要写库存在实现偏差，见 [§9.7](#97-p2-qa_sessions-写入被包在摘要分支内)。

---

## 4. 案件初审链路

### 4.1 时序

```mermaid
sequenceDiagram
    autonumber
    participant FE as 前端
    participant API as FastAPI
    participant DB as PostgreSQL
    participant BG as 后台任务
    participant LLM as DeepSeek

    FE->>API: POST /claims/upload (PDF + 表单)
    API->>API: 校验格式 / 大小（≤20MB）
    API->>DB: INSERT claim_cases(status=reviewing)
    API->>DB: INSERT claim_reviews(status=processing)
    API->>BG: asyncio.create_task(graph.ainvoke)
    API-->>FE: 202 {review_id, case_id}
    Note over FE: 每 5s 轮询

    BG->>BG: 解析 PDF 文本（PyMuPDF，线程池）
    BG->>LLM: 结构化抽取案件画像
    LLM-->>BG: ClaimCaseProfile
    BG->>LLM: 六维并行评分（gather）
    LLM-->>BG: 6 × DimensionScore
    BG->>LLM: 问题诊断（Think 前置）
    LLM-->>BG: IssueList
    BG->>LLM: 生成初审意见
    LLM-->>BG: ClaimReviewSummary
    BG->>DB: UPDATE claim_reviews(status=done, 四段 JSON)

    FE->>API: GET /claims/reviews/{id}
    API-->>FE: status + scores + issues + summary
```

### 4.2 八节点表

| # | 节点 | 实际动作 | 备注 |
|---|---|---|---|
| 1 | `upload_document` | 空跑，直接返回 `{}` | 对象存储占位 |
| 2 | `download_document` | 空跑，直接返回 `{}` | 文件已在 `local_path` |
| 3 | `extract_text` | PyMuPDF 按阅读顺序重排文本块 | 线程池执行，避免阻塞事件循环 |
| 4 | `extract_structured` | LLM 结构化抽取为 `ClaimCaseProfile` | 字段级 Pydantic 校验 |
| 5 | `run_six_dimensions` | 六路 `asyncio.gather` 并行评分 | 单维失败重试 1 次（间隔 1s） |
| 6 | `diagnose_issues` | 汇总维度问题 → 结构化问题清单 | 按 high/medium/low 排序 |
| 7 | `generate_summary` | 生成初审建议与建议金额 | `pay/partial_pay/reject/supplement/investigate` |
| 8 | `save_results` | 写 `structured_data/scores/issues/summary` | 状态置 `done` |

### 4.3 六维评分

| key | 维度 | 权重 | 评分依据 |
|---|---|---|---|
| `material_completeness` | 材料完整性 | 0.25 | 险种必备单证是否齐全 |
| `clause_applicability` | 条款适用性 | 0.25 | 责任条款覆盖 + 免责逐条排查 |
| `liability_reasonableness` | 责任认定合理性 | 0.20 | 出险经过、责任划分与损失是否自洽 |
| `amount_reasonableness` | 金额合理性 | 0.15 | 定损/发票与索赔、保额、免赔额的关系 |
| `document_consistency` | 材料一致性 | 0.10 | 日期逻辑、金额交叉、姓名/车牌交叉（只做矛盾检出） |
| `timeliness_compliance` | 时效合规 | 0.05 | 报案、查勘、定损时效 |

- 权重由代码统一定义，LLM 只给 0–100 分，不给权重。
- 综合分 `weighted_score = Σ(score × weight)`。
- 单维失败：记 50 分 + `issues` 写入“该维度评审失败，建议人工复核”，不阻塞整案。

### 4.4 状态机（`claim_reviews`）

```mermaid
stateDiagram-v2
    [*] --> processing: 上传成功
    processing --> done: 图执行完成
    processing --> failed: 异常 / 超时兜底
    failed --> processing: 重新上传
    done --> [*]
```

### 4.5 三个工程点

| 问题 | 处理 | 代码位置 |
|---|---|---|
| Task 被 GC 回收 | `_background_tasks` 集合持强引用 | `claims.py:256-257` |
| 后台异常静默丢失 | `done_callback` 捕获并写 `failed + error_msg` | `claims.py:230` |
| 服务重启后记录卡死 | 查询时 `processing` 超 10 分钟判 `failed` | `claims.py:294` |

---

## 5. 核赔决策链路

### 5.1 时序（含挂起与恢复）

```mermaid
sequenceDiagram
    autonumber
    participant AD as 核赔员
    participant API as FastAPI
    participant G as 核赔图
    participant CP as PG Checkpointer
    participant DB as PostgreSQL

    AD->>API: POST /adjudications {review_id}
    API->>DB: 校验 review.status=done
    API->>DB: INSERT claim_adjudications(status=processing)
    API->>DB: UPDATE claim_cases(status=pending_decision)
    API->>G: create_task(ainvoke, thread_id=adjudication_{id})
    API-->>AD: 202 {adjudication_id}

    G->>G: load_case → load_policy_context
    G->>G: 三轨并行（规则 / 条款 / 金额）
    G->>G: aggregate_results 决策树
    G->>G: assess_risk → notify_adjuster
    G->>DB: UPDATE status=pending_review
    G->>CP: interrupt(pre_review) 冻结
    Note over G,CP: 图暂停，断点写入 PostgreSQL

    AD->>API: GET /adjudications/pending
    API-->>AD: 预审建议 + 风险标记
    AD->>API: POST /{id}/confirm {action, decision, amount}
    API->>DB: 校验状态与金额
    API->>G: Command(resume=decision)
    G->>G: apply_adjuster_decision → 重算
    G->>DB: UPDATE status=published
    G->>DB: UPDATE claim_cases(status=decided)
    API-->>AD: 发布结果
```

### 5.2 九节点表

| # | 节点 | 职责 | 是否用 LLM |
|---|---|---|---|
| 1 | `load_case` | 读案件画像 + 初审意见 | 否 |
| 2 | `load_policy_context` | 读保单规则 + 条款列表 | 否 |
| 3 | `run_three_tracks` | 三轨并行，`return_exceptions=True` | 部分 |
| 4 | `aggregate_results` | 硬约束否决 + 决策树短路 | 否 |
| 5 | `assess_risk` | 规则兜底标记 + LLM 归并风险 | 是 |
| 6 | `notify_adjuster` | 状态置 `pending_review` | 否 |
| 7 | `adjuster_review` | `interrupt()` 挂起，返回预审展示数据 | 否 |
| 8 | `apply_adjuster_decision` | 合并人工修改，重算应付金额 | 否 |
| 9 | `publish_decision` | 写明细 + 发布决定 + 案件置 `decided` | 否 |

### 5.3 三轨

| 轨 | 内容 | 是否用 LLM | 失败降级 |
|---|---|---|---|
| 规则轨 | 保单效力、报案时效、等待期、保额上限、免赔额、材料齐全 | 否 | 该条记 failed，参与否决 |
| 条款匹配轨 | 逐条比对责任/免责，按条分组 `gather` | 是 | 单条失败丢弃，整轨空结果 |
| 金额核算轨 | 索赔额、保额、免赔额、责任比例、应付额、与初审差额 | 否 | 空结果，决策树跳过金额分支 |

### 5.4 决策树（优先级短路）

```mermaid
flowchart TD
    S(["三轨结果"]) --> R1{"保单失效?"}
    R1 -->|是| REJ["reject"]
    R1 -->|否| R2{"等待期内出险?"}
    R2 -->|是| REJ
    R2 -->|否| R3{"免责条款命中<br/>置信度 ≥ 60?"}
    R3 -->|是| REJ
    R3 -->|否| R4{"报案时效超期?"}
    R4 -->|是| INV["investigate"]
    R4 -->|否| R5{"保险责任已确认?"}
    R5 -->|否| SUP["supplement"]
    R5 -->|是| R6{"关键单证齐全?"}
    R6 -->|否| SUP
    R6 -->|是| R7{"索赔额 > 保额?"}
    R7 -->|是| PART["partial_pay<br/>按保额封顶"]
    R7 -->|否| R8{"核算额与初审建议<br/>差异 > 20%?"}
    R8 -->|是| INV
    R8 -->|否| PAY["pay"]
    PAY --> R9{"初审建议 investigate?"}
    R9 -->|是| INV
    R9 -->|否| DONE(["输出 ai_decision"])
```

评分只用于展示：

| 分数 | 公式 | 用途 |
|---|---|---|
| `rule_score` | `100 - 25 × 硬规则失败数` | 展示 / 排序 |
| `clause_score` | `coverage_conf - exclusion_conf`（命中免责时） | 展示 / 排序 |
| `overall_score` | `rule_score × 0.5 + clause_score × 0.5` | 展示 / 排序 |

> `overall_score` **不参与结论判定**。金额与责任不能靠加权平均抹平，这是金融场景的硬要求。

### 5.5 状态机（`claim_adjudications`）

```mermaid
stateDiagram-v2
    [*] --> processing: 发起核赔
    processing --> pending_review: interrupt 挂起
    processing --> failed: 图异常
    pending_review --> published: 人工确认 + resume
    pending_review --> failed: resume 异常
    published --> [*]
```

### 5.6 确认接口的校验

| 校验 | 失败返回 |
|---|---|
| 角色必须是 `adjuster/supervisor/admin` | 403 |
| `action ∈ {approve, modify}` | 400 |
| `decision ∈ {pay, partial_pay, reject, supplement, investigate}` | 400 |
| 核定金额 ≤ 索赔金额 | 400 |
| 状态必须 `pending_review` | 409 |
| 同一单并发确认 | `asyncio.Lock` 串行 |

---

## 6. 理赔引导链路

### 6.1 五阶段状态机

```mermaid
stateDiagram-v2
    [*] --> intake: 创建会话
    intake --> fact_finding: 满 1 轮
    fact_finding --> documents: 事实覆盖 ≥ 4 项
    documents --> process: 必备单证无缺失
    process --> finished: 满 2 轮且（满 4 轮或用户表示清楚）
    intake --> finished: 强制结束
    fact_finding --> finished: 强制结束
    documents --> finished: 强制结束
    finished --> [*]
```

强制结束条件：总轮数 ≥ `max_turns - 2`，或命中“结束引导 / 不用了 / 没有问题了”等关键词。

### 6.2 七节点表

| # | 节点 | 职责 | 产出 |
|---|---|---|---|
| 1 | `load_context` | 加载会话、案件、初审报告、单证清单 | `current_stage` `checklist` `case_profile` |
| 2 | `check_stage` | 纯逻辑判定阶段推进或结束 | 新阶段 / 轮数重置 |
| 3 | `evaluate_answer` | 评估回答质量，抽取事实与已提供单证 | `last_answer_quality` `collected_facts` |
| 4 | `generate_response` | 按阶段 prompt 生成下一句引导 | `messages` |
| 5 | `generate_report` | 生成 `GuidanceReport` | `report` |
| 6 | `save_report` | 写 `guidance_sessions.report`，状态置 `finished` | 副作用 |
| 7 | `save_memory` | 摘要压缩 + 会话持久化 | 副作用 |

### 6.3 阶段约束

| 阶段 | 最小轮数 | 最大轮数 | 推进条件 |
|---|---|---|---|
| `intake` | 1 | 3 | 满足最小轮数即推进 |
| `fact_finding` | 3 | 8 | 事实覆盖 ≥ 4 项（按险种） |
| `documents` | 2 | 6 | 必备单证无缺失 |
| `process` | 2 | 4 | 满 2 轮且（满 4 轮或用户表示清楚） |
| `finished` | — | — | 终态 |

### 6.4 回答质量四档

| 质量 | 判定 | 策略 |
|---|---|---|
| `rich` | 时间/地点/经过/损失都有 | 推进阶段 |
| `basic` | 方向对但缺关键细节 | 补问一个细节 |
| `vague` | 信息很少或答非所问 | 换一种问法 |
| `no_answer` | 明确不知道或为空 | 给示例或跳过该维度 |

单话题追问上限 2 次，超过自动换问法或跳过。

### 6.5 与初审的联动

```mermaid
flowchart LR
    R["已完成初审<br/>claim_reviews"] -->|claim_review_id| G["引导会话<br/>预填案件画像"]
    G -.->|"未实现"| R2["自动建案 + 触发初审"]
    style R2 stroke-dasharray:4 3
```

现状是**单向**的：引导可以读初审报告预填上下文，但引导产出的报告不能反向建案或触发初审。见 [§9.4](#94-p1-引导--初审只有单向联动)。

---

## 7. 跨 Agent 联动

### 7.1 已实现与未实现

| 联动 | 方向 | 状态 | 载体 |
|---|---|---|---|
| 初审 → 核赔 | 人工触发 | 已实现 | `POST /adjudications {review_id}` |
| 初审 → 引导 | 单向预填 | 已实现 | `guidance_sessions.claim_review_id` |
| 引导 → 初审 | 自动建案 | 未实现 | — |
| 初审 → 核赔（自动） | Pipeline | 未接线 | `Orchestrator._run_pipeline` |
| 核赔驳回 → 补件引导 | Pipeline C | 未实现 | 仅设计稿 |

### 7.2 Pipeline 现状

```mermaid
flowchart LR
    U1["统一入口 multi_agent"] -->|只回卡片| C1["pipeline_plan"]
    P0["POST /pipelines/claim-process"] -->|202| PR[("pipeline_runs")]
    PR --> CR["案件初审"] --> AJ["核赔预审"] --> HITL["pending_review"]
    HITL -->|confirm / resume| PUB["published"]
```

Pipeline 有独立入口 `POST /api/v1/pipelines/claim-process`：上传 PDF 后自动跑「初审 → 核赔预审」，停在人工确认点。统一入口 `multi_agent` 仍只回卡片，因为聊天协议塞不进 multipart 文件。落地细节与验证见 [§12](#12-附pipeline-打通方案已落地)。

### 7.3 context 契约

Pipeline 串联时，前序结果通过 `context` 注入后序：

| 字段 | 来源 | 消费方 |
|---|---|---|
| `review_id` | 初审 `structured_output` | 核赔 `load_case` |
| `case_id` | 初审 `structured_output` | 核赔 `load_case` |
| `claimant_id` | 初审 `structured_output` | 权限校验 |
| `adjudication_id` | `_ensure_adjudication_row` | 核赔全图 |
| `{agent}_result` | 每步 `structured_output` | 聚合结果 |

---

## 8. 数据模型

### 8.1 ER 图

```mermaid
erDiagram
    users ||--o{ claim_cases : "报案人"
    users ||--o{ claim_reviews : "提交"
    users ||--o{ claim_adjudications : "核赔员"
    users ||--o{ guidance_sessions : "发起"
    users ||--o{ qa_sessions : "提问"

    policies ||--o{ policy_clauses : "包含"
    policies ||--o{ claim_cases : "承保"

    claim_cases ||--o{ claim_case_files : "材料"
    claim_cases ||--o{ claim_reviews : "初审"
    claim_cases ||--o{ claim_adjudications : "核赔"

    claim_reviews ||--o| claim_adjudications : "一对一"
    claim_adjudications ||--o{ claim_adjudication_items : "三轨明细"

    users {
        uuid id PK
        varchar tenant_id
        varchar role
    }
    claim_cases {
        uuid id PK
        varchar case_no
        varchar status
        numeric claim_amount
    }
    claim_reviews {
        uuid id PK
        uuid case_id FK
        varchar status
        jsonb scores
        jsonb summary
    }
    claim_adjudications {
        uuid id PK
        uuid review_id FK
        varchar status
        varchar decision
        numeric approved_amount
    }
    claim_adjudication_items {
        uuid id PK
        uuid adjudication_id FK
        varchar item_type
        int ai_score
        int final_score
    }
```

### 8.2 表职责

| 表 | 职责 | 关键约束 |
|---|---|---|
| `users` | 四类角色账号 | `UNIQUE(tenant_id, email)` |
| `policies` | 产品/条款版本 + 规则配置 | `UNIQUE(tenant_id, policy_no, version)` |
| `policy_clauses` | 条款正文，按类型分层 | `clause_type ∈ coverage/exclusion/definition/condition` |
| `knowledge_pending_queue` | 低置信问题待办 | `status ∈ pending/resolved/dismissed` |
| `claim_cases` | 案件主表 | `UNIQUE(tenant_id, case_no)` |
| `claim_case_files` | 单证文件 | `ON DELETE CASCADE` |
| `claim_reviews` | 初审报告 | `status ∈ pending/processing/done/failed` |
| `claim_adjudications` | 核赔单 | `review_id UNIQUE`，一稿一单 |
| `claim_adjudication_items` | 三轨逐条明细 | `item_type ∈ rule/clause/amount` |
| `guidance_checklist` | 单证清单模板 | 按险种 + 阶段 |
| `guidance_sessions` | 引导会话 | `thread_id UNIQUE` |
| `qa_sessions` | 问答摘要 | `thread_id UNIQUE` |

### 8.3 状态迁移总表

| 实体 | 状态序列 | 触发点 |
|---|---|---|
| `claim_cases` | `reported → reviewing → pending_decision → decided` | 手动建案 / 上传 / 发起核赔 / 发布 |
| `claim_reviews` | `processing → done / failed` | 后台图完成 / 异常或超时 |
| `claim_adjudications` | `processing → pending_review → published` | 发起 / interrupt / 确认 |
| `guidance_sessions` | `in_progress → finished` | 创建 / 生成报告 |
| `knowledge_pending_queue` | `pending → resolved / dismissed` | 入队 / 人工处理 |

> `closed` 定义了但从未写入；`reported` 仅在手动建案时使用。见 [§9.3](#93-p1-案件状态机不闭合)。

### 8.4 thread_id 规则

| Agent | 格式 | 用途 |
|---|---|---|
| QA | `user_{user_id}_session_{session_id}` | 多轮记忆 |
| Claim Review | 不使用 | 一次性任务，无 checkpointer |
| Adjudication | `adjudication_{adjudication_id}` | 挂起/恢复必须同 ID |
| Guidance | `user_{user_id}_session_{session_id}` | 跨轮阶段推进 |

---

## 9. 实现偏差清单

> 这一节是本文最有价值的部分：它决定了这个项目在答辩/面试里哪些话能说、哪些话会被追问穿。

### 9.1 已修复：Pipeline 入口

| 项 | 内容 |
|---|---|
| 原现象 | `Orchestrator._run_pipeline()` / `claim_process` 全项目无调用方；`multi_agent` 只回卡片 |
| 修复 | 新增 `POST /api/v1/pipelines/claim-process` 与 `pipeline_runs` 表；上传后自动跑「初审 → 核赔预审」，停在 `pending_review`；核赔步骤使用 `adjudication_{id}` 线程，与 confirm 对齐 |
| 证据 | `backend/api/v1/pipelines.py`、`backend/core/pipeline.py`、`backend/core/orchestrator.py` |
| 验证 | 45 秒到 `awaiting_review`；确认后 Pipeline 置 `published`；`scripts/smoke_test_pipeline.py` 通过 |
| 剩余边界 | 统一入口 `multi_agent` 仍只回卡片（上传类任务走独立接口）；“综合分 <60 自动转调查”的分支未单独实现，调查结论由核赔决策树给出 |

### 9.2 已修复：知识闭环回写

| 项 | 内容 |
|---|---|
| 原现象 | `resolve_pending` 只 `UPDATE status`，不写 `policy_clauses`，不写 Milvus |
| 修复 | resolve 时把「问题 + 核赔解读」拼成知识块，BGE-M3 嵌入后 upsert 到 Milvus（`chunk_type=qa_resolution`，`document_id=待办 id`）；重复补录先删旧 chunk，忽略时清理 |
| 证据 | `backend/api/v1/knowledge.py`；迁移新增 `answer` / `knowledge_chunk_id` |
| 验证 | 补充前 `llm_direct` 0.2807、无出处；补充后 `rag` 0.9999，出处第一条为「核赔补充解读」 |
| 剩余边界 | 待办没有 `policy_id` 时，带保单过滤的检索不会命中；这类解读只对不带过滤的问答生效 |

### 9.3 P1 案件状态机不闭合

| 项 | 内容 |
|---|---|
| 现象 | `reported` 只在手动建案接口写入，上传路径直接建 `reviewing`；`closed` 从未到达；`decided` 后无归档、无回写核心系统 |
| 证据 | `scripts/init_db.sql:102-104`；`claims.py:72`；`adjudication/nodes.py:842` |
| 影响 | 案件生命周期讲不完整，无法回答“结案之后呢” |
| 建议 | 发布后增加 `closed` 动作（人工结案或定时归档），补 `closed_at` 字段 |

### 9.4 P1 引导 → 初审只有单向联动

| 项 | 内容 |
|---|---|
| 现象 | `guidance_sessions.claim_review_id` 只读已有初审；引导报告不能建案、不能触发初审 |
| 证据 | `backend/api/v1/guidance.py:58`；`guidance/nodes.py:207` |
| 影响 | 设计稿 5.4 的“阶段 5 报告成为 5.2 输入”未实现 |
| 建议 | 报告生成后提供 `POST /claims/cases/from-guidance`，或允许 `upload` 接受结构化报告作为输入 |

### 9.5 P1 六维降级会压低综合分

| 项 | 内容 |
|---|---|
| 现象 | 失败维度记 50 分，仍按 0.25 权重计入 `weighted_score` |
| 证据 | `claim_review/nodes.py:177`、`:215` |
| 影响 | 综合分被系统性拉低约 7.5 分；结论可能因此从 `pay` 滑向 `supplement` |
| 建议 | 降级维度从分母剔除后重算，或报告显式标注“含 N 个降级维度，综合分仅供参考” |

### 9.6 已修复：挂起态持久化

| 项 | 内容 |
|---|---|
| 原现象 | 使用 `MemorySaver`，后端重启后未确认核赔单与进行中引导会话丢失 |
| 修复 | 默认改用 `PostgresSaver`（`langgraph-checkpoint-postgres`），断点写入 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`；数据库不可用时回退 `MemorySaver` |
| 证据 | `backend/core/memory.py`；`CHECKPOINTER_BACKEND=postgres` |
| 验证 | 停在 `pending_review` 后重启后端，`confirm` 仍能 `resume` 并发布（17 条明细） |
| 剩余边界 | 多副本部署需确认检查点表的连接池与写入并发；回退模式下仍会丢 |

### 9.7 P2 qa_sessions 写入被包在摘要分支内

| 项 | 内容 |
|---|---|
| 现象 | `save_memory_node` 的 UPSERT 缩进在 `if should_summarize` 内，只有 ≥10 轮才写库 |
| 证据 | `backend/agents/qa/nodes.py:794-807` |
| 影响 | 前 9 轮会话没有 `qa_sessions` 记录；`existing_summary` 始终为空 |
| 建议 | 把 UPSERT 移出条件分支；摘要触发改为“每 10 轮一次”而非“≥10 轮每轮一次” |

### 9.8 P1 降级返回值与 Agent State 结构不匹配

| 项 | 内容 |
|---|---|
| 现象 | 第二层 Agent 降级只返回 `content`，第三层系统兜底返回 `messages: []`；编排层只从 `messages[-1].text` 取正文 |
| 证据 | `backend/core/retry.py:117-170`；`backend/core/orchestrator.py:176-178` |
| 影响 | 真正触发降级时，`success=True` 但 `content` 为空字符串，用户看不到兜底文案 |
| 建议 | 降级结果统一包成 `messages=[AIMessage(content=...)]`，或编排层增加 `content` 字段兜底读取 |

> 附带一处注释与常量不一致：`retry.py:34` 注释写“最多等 30 秒”，实际 `TIMEOUT_PER_ATTEMPT = 5*60`（5 分钟）。

### 9.9 偏差总表

| 编号 | 问题 | 优先级 | 影响面 |
|---|---|---|---|
| 9.1 | Pipeline 串联 | 已修复 | 架构叙事 |
| 9.2 | 知识闭环回写 | 已修复 | 核心卖点 |
| 9.3 | 案件状态机不闭合 | P1 | 业务完整性 |
| 9.4 | 引导→初审单向 | P1 | 跨 Agent 协同 |
| 9.5 | 降级压低综合分 | P1 | 评分可信度 |
| 9.6 | 挂起态持久化 | 已修复 | 部署形态 |
| 9.7 | 摘要写库缩进 | P2 | 多轮记忆 |
| 9.8 | 降级返回值不匹配 | P1 | 容错可用性 |

---

## 10. 接口清单

### 10.1 认证

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/auth/login` | 公开 | 返回 JWT |
| GET | `/api/v1/auth/me` | 登录 | 当前用户信息 |

### 10.2 条款问答

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/qa/chat` | 登录 | 非流式问答 |
| POST | `/api/v1/qa/chat/stream` | 登录 | SSE 流式 |
| GET | `/api/v1/qa/sessions/{session_id}/history` | 登录 | 历史 + 摘要 |

### 10.3 案件审核

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/claims/cases` | 登录 | 手动建案 |
| GET | `/api/v1/claims/cases` | 登录 | 案件列表（按角色过滤） |
| POST | `/api/v1/claims/upload` | 登录 | PDF 上传，202 |
| GET | `/api/v1/claims/reviews/{id}` | 本人或员工 | 轮询初审结果 |
| DELETE | `/api/v1/claims/reviews/{id}` | 本人或员工 | 删除记录 |
| GET | `/api/v1/claims/reviews` | 登录 | 报告列表 |
| GET | `/api/v1/claims/policies` | 登录 | 可选保单 |

### 10.4 核赔决策

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/adjudications` | 员工 | 发起预审，202 |
| GET | `/api/v1/adjudications/pending` | 员工 | 待确认列表 |
| GET | `/api/v1/adjudications` | 登录 | 核赔单列表 |
| GET | `/api/v1/adjudications/by-review/{review_id}` | 登录 | 按初审报告查 |
| GET | `/api/v1/adjudications/{id}` | 本人或员工 | 详情 |
| POST | `/api/v1/adjudications/{id}/confirm` | 员工 | approve / modify |

### 10.5 理赔引导

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/guidance/sessions` | 登录 | 创建会话，201 |
| POST | `/api/v1/guidance/sessions/{id}/chat` | 本人 | 非流式对话 |
| POST | `/api/v1/guidance/sessions/{id}/chat/stream` | 本人 | SSE 流式 |
| GET | `/api/v1/guidance/sessions/{id}/report` | 本人 | 引导报告 |
| GET | `/api/v1/guidance/sessions` | 登录 | 会话列表 |

### 10.6 知识库运营

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/v1/knowledge/pending` | 员工 | 待补充问题 |
| POST | `/api/v1/knowledge/pending/{id}/resolve` | 员工 | resolved / dismissed |

### 10.7 统一入口

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/chat/stream` | 登录 | 意图路由 + SSE |

---

## 11. 降级与容错矩阵

| 层级 | 触发条件 | 处理 | 用户可见结果 |
|---|---|---|---|
| 第一层：重试 | 网络抖动 / LLM 超时 | 间隔 1s / 3s，最多 2 次 | 无感 |
| 第二层：Agent 降级 | 重试仍失败 | 问答直答；审核单维 50 分；核赔单轨空结果 | 带“暂无依据 / 建议人工复核”提示 |
| 第三层：系统兜底 | 全部失败 | 错误落库 + 友好文案 | “系统处理请求时遇到问题，请稍后再试” |

单点降级的具体表现：

| 故障点 | 降级行为 | 是否阻塞主流程 |
|---|---|---|
| Web Search MCP | 返回空列表 | 否 |
| 单维评分 | 50 分 + 人工复核标记 | 否 |
| 单条条款匹配 | 丢弃该条 | 否 |
| 单轨核赔 | 空结果，决策树跳过对应分支 | 否 |
| 结构化抽取 | 用原文兜底评审 | 否 |
| 后台任务异常 | `failed + error_msg` | 是（可重提） |

---

## 12. 附：Pipeline 打通方案（已落地）

### 12.1 什么叫“打通”

> 让两个 Agent 能被**同一个请求**按顺序调用，并在人工确认点**正确停下**，而不是两个独立接口加一段注释。
> 本方案已于 2026-11-19 落地，入口为 `POST /api/v1/pipelines/claim-process`。

判断标准只有一条：**存在一个真实可调用的入口，调用后能看到 step 1 产出被 step 2 消费，且 step 2 停在 `pending_review`。**

### 12.2 四个必须解决的问题

| # | 问题 | 原因 | 解法 |
|---|---|---|---|
| 1 | 入口缺失 | 没有任何 API 调用 `pipeline_mode=True` | 新增 `POST /api/v1/pipelines/claim-process` |
| 2 | 输入不匹配 | 聊天文本没有 PDF 路径，初审图跑不了 | Pipeline 入参改为 `review_id + case_id`，要求初审已完成 |
| 3 | 中断语义 | `ainvoke` 在 `interrupt()` 返回“已暂停”，不是“已完成” | 把 `metadata.interrupted=True` 视为正常终点，返回 `pending_review` |
| 4 | 失败与幂等 | 中途失败会留下半成品；重复触发会建多张单 | 失败置 `failed` 并保留已完成步骤；`review_id` 唯一约束 + 复用已有单 |

### 12.3 目标态时序

```mermaid
sequenceDiagram
    autonumber
    participant FE as 前端
    participant API as Pipeline API
    participant ORC as Orchestrator
    participant CR as 初审图
    participant AJ as 核赔图
    participant DB as PostgreSQL

    FE->>API: POST /pipelines/claim-process {review_id, case_id}
    API->>DB: 校验 review.status=done
    API->>DB: 查/建 claim_adjudications（幂等）
    API->>ORC: create_task(handle(pipeline_mode=True))
    API-->>FE: 202 {pipeline_id, adjudication_id}

    ORC->>CR: step 1（可选：已有报告则跳过）
    CR-->>ORC: structured_output
    ORC->>AJ: step 2，注入 review_id / case_id
    AJ-->>ORC: __interrupt__ + pre_review_summary
    ORC->>DB: 记录 pipeline 完成（停在人工确认）
    FE->>API: GET /pipelines/{id}
    API-->>FE: step 1 done · step 2 pending_review
```

### 12.4 改动清单

| 文件 | 改动 | 说明 |
|---|---|---|
| `backend/api/v1/pipelines.py` | 新建 | 入参校验、202、进度查询 |
| `backend/api/router.py` | 注册 `/pipelines` | — |
| `backend/core/orchestrator.py` | 消费 `metadata.interrupted`；失败落状态 | 现在只判断 `success` |
| `backend/db/migrations.py` | 新增 `pipeline_runs` 表或复用 `claim_adjudications` | 记录 step 进度 |
| `frontend/src/views/claims/ClaimReviewReportView.vue` | 增加“一键进入核赔” | 传 `review_id` |
| `frontend/src/views/adjudications/` | 展示 pipeline 进度与待确认 | — |

### 12.5 验收标准

| # | 验收项 | 通过标准 |
|---|---|---|
| 1 | 入口可用 | `POST /pipelines/claim-process` 返回 202 与 `adjudication_id` |
| 2 | 数据贯通 | 核赔单的 `review_id` 与入参一致，`pre_review_summary` 非空 |
| 3 | 正确暂停 | 接口返回后 `claim_adjudications.status = pending_review` |
| 4 | 可恢复 | `POST /adjudications/{id}/confirm` 能续跑并置 `published` |
| 5 | 幂等 | 同一 `review_id` 重复调用返回同一 `adjudication_id` |
| 6 | 失败可查 | 任一步异常时状态为 `failed`，`error_msg` 有内容 |

---

## 附录 A：四张图横向对比

| 维度 | QA | Claim Review | Adjudication | Guidance |
|---|---|---|---|---|
| 节点数 | 10 | 8 | 9 | 7 |
| 条件边 | 3 | 0 | 0 | 1 |
| 暂停点 | 无 | 无 | 1 个 `interrupt` | 无 |
| 生命周期 | 单请求 | 后台任务 | 跨请求 | 跨多轮 |
| Checkpointer | 有 | 无 | 有 | 有 |
| 调用方式 | `ainvoke` / SSE | `create_task` | `create_task` + `Command(resume)` | `ainvoke` / SSE |
| 202 + 轮询 | 否 | 是 | 是 | 否 |
| 流式 | 是 | 否 | 否 | 是 |

## 附录 B：术语

| 术语 | 含义 |
|---|---|
| HitL | Human-in-the-Loop，人工在环 |
| interrupt / resume | LangGraph 的图暂停与断点恢复 |
| Checkpointer | 保存图状态的持久化组件 |
| 三轨 | 规则轨、条款匹配轨、金额核算轨 |
| 六维 | 材料完整性、条款适用性、责任认定、金额、一致性、时效 |
| 硬约束 | 一票否决的规则，不参与加权 |
