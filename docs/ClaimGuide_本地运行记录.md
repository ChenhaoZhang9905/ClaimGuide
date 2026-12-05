# ClaimGuide 本地运行记录

> 日期：2026-11-19
> 目的：把「上传 → 初审 → 核赔 → 人工确认 → 发布」整条链路真实跑通，并记录环境、修复与验证结果。
> 结论：**四个 Agent 全部可运行**；修复 3 个阻断性问题，并补齐「失败重试 + 断点持久化」两个可靠性缺口。

---

## 1. 运行环境

| 项 | 值 |
|---|---|
| Python | `C:\Users\pawna\.conda\envs\claimguide\python.exe`（3.11.18） |
| 后端 | FastAPI + Uvicorn，`127.0.0.1:8000` |
| PostgreSQL | Docker 容器 `edu_agent_postgres`，宿主 `5433` |
| Milvus | Docker 容器 `edu_agent_milvus`，宿主 `19531` |
| 数据库 | 新建 `claimguide`（未使用旧 `eduagent` 库） |
| 向量集合 | 新建 `claimguide_knowledge`（未动旧 `knowledge_domain`） |
| 大模型 | `deepseek-v4-flash`（工厂已设置 `thinking: disabled`） |
| 本地模型 | `backend/models/` 下 BGE-M3 / BGE-Reranker / MiniLM，均已加载 |
| Checkpointer | `PostgresSaver`，断点写入 `claimguide` 库 |

> Docker 容器是 EduAgent 项目遗留的同端口实例，ClaimGuide 直接复用；为避免污染，数据库与向量集合都新建了独立命名空间。

---

## 2. 初始化步骤

```bash
# 1) 建库 + 建表（容器内执行）
docker exec edu_agent_postgres psql -U eduagent_user -d postgres -c "CREATE DATABASE claimguide;"
docker exec -i edu_agent_postgres psql -U eduagent_user -d claimguide < scripts/init_db.sql

# 2) 种子数据（必须带 DB_NAME 覆盖）
PYTHONPATH=. DB_NAME=claimguide python scripts/seed_data.py
PYTHONPATH=. DB_NAME=claimguide python scripts/seed_claim_data.py

# 3) 新建独立向量集合并导入条款
MILVUS_COLLECTION=claimguide_knowledge PYTHONPATH=. python scripts/init_milvus.py
MILVUS_COLLECTION=claimguide_knowledge PYTHONPATH=. python scripts/build_knowledge_base.py \
    --file samples/policy_auto_sample.md \
    --policy-id 11111111-1111-1111-1111-111111111111 \
    --version 2026 --no-context

# 4) 启动后端
PYTHONPATH=. DB_NAME=claimguide MILVUS_COLLECTION=claimguide_knowledge \
    python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

种子数据结果：5 个账号、3 份保单、30 条条款、34 项引导清单、1 个演示案件（初审已完成）、1 条知识待办。

---

## 3. 运行中发现并修复的问题

### 3.1 核赔加载保单时 UUID 参数类型错误（阻断）

| 项 | 内容 |
|---|---|
| 现象 | 发起核赔后 4 秒内 `failed`，日志 `asyncpg DataError: expected str, got UUID` |
| 位置 | `backend/agents/adjudication/nodes.py` → `load_policy_context_node` |
| 原因 | `state["policy_id"]` 来自 `load_case` 的 UUID 对象，SQL 里用 `id::text = :policy_id`，asyncpg 推断为 text，拒绝 UUID |
| 修复 | 参数改为 `str(state.get("policy_id") or "")` |
| 验证 | 同一请求 16 秒进入 `pending_review` |

### 3.2 问答节点在 Windows 下中文日期编码失败（阻断）

| 项 | 内容 |
|---|---|
| 现象 | `POST /qa/chat` 返回 500：`'locale' codec can't encode character '\u5e74'` |
| 位置 | `backend/agents/qa/nodes.py` → `_current_datetime_str` |
| 原因 | `strftime("%Y年%m月%d日")` 在 Windows 默认 locale 下无法编码中文 |
| 修复 | 改为 f-string 拼接：`f"{now.year}年{now.month:02d}月{now.day:02d}日 ..."` |
| 验证 | 问答返回 200，RAG 命中 3 条条款出处 |

### 3.3 向量集合名与旧项目冲突（环境阻断）

| 项 | 内容 |
|---|---|
| 现象 | 检索到旧 EduAgent 的 23 条向量（`course_id/source_name` 字段），`policy_id` 为空，置信度接近 0 |
| 原因 | 集合名硬编码为 `knowledge_domain`，与同机 EduAgent 共用 |
| 修复 | `config.py` 新增 `milvus_collection`；`knowledge_base.py` / `init_milvus.py` 改为读配置；`.env.example` 补充说明 |
| 使用 | 启动时设置 `MILVUS_COLLECTION=claimguide_knowledge`，旧集合保持不变 |

> 注意：`scripts/init_milvus.py` 在集合已存在时会 **drop 重建**。切换集合名前务必确认名称，避免误删其他项目数据。

---

## 4. 验证结果

### 4.1 条款问答（RAG）

| 问题 | 模式 | 置信度 | 出处 | 耗时 |
|---|---|---|---|---|
| 本保单的免赔额是多少？ | `rag` | 0.8138 | 3 条（3.3 免赔额 / 2.4 其他免责 / 5.2 保险金额） | 5.9s |
| 车辆停放期间被撞，车损险赔不赔？ | `llm_direct` | 0.3920 | 0 | 5.1s |

第一问正确答出「每次事故免赔额 500 元」并附条款号；第二问因样例条款未直接覆盖该表述，按设计降级为直答并提示“条款库暂无直接依据”。

### 4.2 案件初审（六维）

| 指标 | 结果 |
|---|---|
| 上传响应 | `202` + `review_id` / `case_id` |
| 完成耗时 | 约 30 秒 |
| 综合分 | 74.6 / 71.7（两次样例） |
| 六维 | 78 / 82 / 62 / 72 / 78 / 72 |
| 问题清单 | 14 条 |
| 初审建议 | `investigate` |

样例 PDF 故意保留了一处矛盾（“被后方车辆倒车碰撞”但受损部位在前部），模型在「责任认定合理性」和「材料一致性」维度识别出了该矛盾，说明六维不是走过场。

### 4.3 核赔决策（三轨 + HitL）

| 指标 | 结果 |
|---|---|
| 预审耗时 | 约 16 秒 |
| 状态流转 | `processing → pending_review → published` |
| AI 结论 | `supplement`（关键单证缺失） |
| 建议金额 | 2,380 元（3,200 × 0.9 − 500 免赔额） |
| 规则轨 | 6 条规则，`material_complete` 未通过 |
| 条款轨 | 置信度 82，未命中免责 |
| 风险标记 | 9 条（单证缺失 / 单证矛盾 / 查勘缺失 / 免赔约定等） |
| 人工确认 | `modify → investigate`，成功 resume |
| 三轨明细 | 17 条写入 `claim_adjudication_items` |

### 4.4 理赔引导（五阶段）

| 指标 | 结果 |
|---|---|
| 会话创建 | `201`，返回开场白 |
| 对话轮次 | 4 轮（intake → fact_finding → finished） |
| 结束方式 | 用户输入“结束引导”触发强制结束 |
| 报告 | 材料准备度 58 / 100，三维度评分 + 缺失单证清单 + 后续时效 |

### 4.5 端到端冒烟

`scripts/smoke_test.py` 一次通过：

```
上传 → 初审 71.7（investigate）→ 核赔 supplement / 2380 → 确认 → published
case_id=3cf42850-63a7-414a-83c1-881b02139284
items=17
```

---

## 5. 复验命令

```bash
# 后端已启动的前提下
PYTHONPATH=. python scripts/smoke_test.py

# 指定其他样例
PYTHONPATH=. python scripts/smoke_test.py --pdf samples/claim_auto_sample.pdf
```

冒烟脚本每次会新建一个案件，不会覆盖历史数据。

---

## 6. 运行后仍存在的问题

| # | 问题 | 影响 | 建议 |
|---|---|---|---|
| 1 | 初审建议 `investigate` 只在核赔结论为 `pay` 时覆盖 | 出现“初审建议调查、核赔结论补件”的口径不一致 | 明确优先级：调查建议是否应覆盖 `supplement/partial_pay` |
| 2 | 样例 PDF 的矛盾是人为设计 | 初审会稳定判 `investigate`，不适合演示“顺利赔付” | 另做一份无矛盾的 `claim_auto_clean.pdf` |

> 原第 1 条（核赔 `failed` 不能重试）与原第 3 条（挂起态在进程内）已在 2026-11-19 后续修复，见 §8。

---

## 7. 本次新增/修改文件

| 文件 | 变更 |
|---|---|
| `backend/agents/adjudication/nodes.py` | UUID 参数转 str |
| `backend/agents/qa/nodes.py` | 中文日期改用 f-string |
| `backend/config.py` | 新增 `milvus_collection` |
| `backend/core/knowledge_base.py` | 集合名读配置 |
| `scripts/init_milvus.py` | 集合名读配置 |
| `scripts/build_knowledge_base.py` | 输出实际集合名 |
| `.env.example` | 补充 `MILVUS_COLLECTION` |
| `samples/claim_auto_sample.pdf` | 新增 2 页中文案件样例（38KB） |
| `scripts/smoke_test.py` | 新增端到端冒烟脚本 |
| `backend/core/memory.py` | 默认 PostgresSaver + 异步适配层；新增 `delete_thread_checkpoint` |
| `backend/api/v1/adjudications.py` | `failed` / 卡死 `processing` 允许原地重试；抽出 initial_state 构造 |
| `backend/config.py` | 新增 `checkpointer_backend` / `checkpointer_pool_size` |
| `.env.example` | 补充 `CHECKPOINTER_BACKEND` / `CHECKPOINTER_POOL_SIZE` |
| `requirements.txt` | 增加 `langgraph-checkpoint-postgres` / `psycopg[binary,pool]` |

---

## 8. 后续修复：失败重试 + 断点持久化

### 8.1 核赔失败/卡死可重试

**改动**：`POST /adjudications` 遇到已有核赔单时，不再一律返回旧单：

| 原状态 | 行为 |
|---|---|
| `published` / `pending_review` | 直接返回旧单（`retried=false`） |
| `failed` | 清旧明细与旧断点，同一 `adjudication_id` 重置为 `processing` 后重跑（`retried=true`） |
| `processing` 超过 5 分钟 | 视为任务已死，同上重跑（`retried=true`） |
| `processing` 未超时 | 返回旧单，避免重复跑 |

重试前必须调用 `delete_thread_checkpoint("adjudication_{id}")`，否则图会从上次失败的位置续跑，而不是从 `load_case` 重新开始。

**验证**：

- 失败单 `355807aa…` 重新发起 → `202 retried=true` → 16 秒回到 `pending_review`；
- 手动把 `updated_at` 改到 10 分钟前（临时禁用触发器）→ 重新发起 → `retried=true` → 12 秒回到 `pending_review`。

### 8.2 挂起态持久化

**改动**：`backend/core/memory.py` 默认使用 `PostgresSaver`，断点写入 `claimguide` 库的 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`。LangGraph 异步图只认 async checkpointer，因此加了一层薄适配，把 `aget_tuple` / `alist` / `aput` / `aput_writes` / `adelete_thread` 桥到线程池。

**验证**：

1. 发起核赔，停在 `pending_review`；数据库 `checkpoints` 中该 thread 有 8 条记录；
2. 杀掉后端进程并重启；
3. `GET /adjudications/{id}` 仍返回 `pending_review`；
4. `POST /confirm` → `published`，17 条明细，无重复。

**回归**：QA 问答（RAG 0.9382）与引导会话（intake → fact_finding）在切换后均正常。

**开关**：`CHECKPOINTER_BACKEND=memory` 可回退进程内模式（仅测试用）；数据库不可用时自动回退并打 warning。

---

## 9. 知识闭环回写（2026-11-19 下午）

### 9.1 改动

| 位置 | 变更 |
|---|---|
| `scripts/init_db.sql` / `backend/db/migrations.py` | `knowledge_pending_queue` 新增 `answer`、`knowledge_chunk_id` |
| `backend/api/v1/knowledge.py` | resolve 支持 `answer`；`resolved` 要求 ≥10 字；忽略时清理旧向量 |
| `frontend/src/api/knowledge.ts` | `resolve(id, action, answer?)` |
| `frontend/src/views/knowledge/KnowledgePendingView.vue` | 「补录解读」弹窗 + 已补充解读展示列 |

写入逻辑：

```
问题 + 解读 → 拼成「【核赔补充解读】」文本
  → BGE-M3 encode（dense + sparse）
  → delete_document_chunks(待办 id)   # 幂等
  → upsert_chunks(chunk_type=qa_resolution, document_id=待办 id)
  → UPDATE status=resolved, answer=..., knowledge_chunk_id=...
```

### 9.2 闭环验证

用种子待办 `f0000001-…`（问题：车辆停放期间被撞但找不到肇事方，本保单能赔多少？）做前后对比：

| 阶段 | 模式 | 置信度 | 出处 |
|---|---|---|---|
| 补充前 | `llm_direct` | 0.2807 | 无 |
| 补充后 | `rag` | **0.9999** | 第一条即「核赔补充解读 · 车辆停放期间被撞…」 |

补充后的回答直接引用了第 1.1 条碰撞责任、第 3.2 条单证要求、第 3.3 条赔付公式与 500 元免赔额，并提示“未附加无法找到第三方特约时应转人工核赔”。

### 9.3 边界验证

| 场景 | 结果 |
|---|---|
| 重复补录同一待办 | 仍只有 1 个 chunk，内容更新为最新解读（同 chunk_id） |
| 先补录、再忽略 | `document_id` 下 chunk 数变为 0，向量清理成功 |
| 知识库总量 | 20 个 chunk = 19 条条款 + 1 条 `qa_resolution` |

### 9.4 已知边界

待办记录没有 `policy_id` 时，写入的 chunk `policy_id` 为空；带保单过滤的检索不会命中，只对不带过滤的问答生效。

---

## 10. Pipeline 打通（2026-11-19 傍晚）

### 10.1 实现

| 位置 | 变更 |
|---|---|
| `scripts/init_db.sql` / `backend/db/migrations.py` | 新增 `pipeline_runs`（status / current_step / review_id / adjudication_id / error_msg） |
| `backend/api/v1/pipelines.py` | `POST /pipelines/claim-process`（multipart，202）、`GET /pipelines/{id}`、`GET /pipelines` |
| `backend/core/pipeline.py` | 后台执行 Orchestrator `claim_process`，把进度写进 `pipeline_runs`，清理临时文件 |
| `backend/core/orchestrator.py` | 核赔步骤使用 `adjudication_{id}` 线程（与 confirm 对齐）；降级时终止后续步骤；metadata 回传 adjudication_id |
| `backend/agents/adjudication/nodes.py` | 发布时同步把 `pipeline_runs` 置 `published` |
| 前端 | 提交页新增「自动进入核赔」；新增 `/pipelines/:id` 进度页（两步 stepper + 待确认入口） |
| `scripts/smoke_test_pipeline.py` | 新增 Pipeline 端到端冒烟 |

### 10.2 验证

| 项 | 结果 |
|---|---|
| 入口 | `POST /pipelines/claim-process` → 202 + `pipeline_id` / `review_id` / `case_id` |
| 初审阶段 | 约 30 秒，`review=done`，综合分 70.7–72.3 |
| 核赔阶段 | 约 12–15 秒，`adj=pending_review`，AI 建议 2380 元 |
| 总耗时 | 约 45 秒到 `awaiting_review` |
| 人工确认 | `POST /adjudications/{id}/confirm` → `published` |
| Pipeline 回写 | 确认后 `status=published`、`current_step=done` |
| 冒烟脚本 | `scripts/smoke_test_pipeline.py` 通过 |

### 10.3 已修的集成缺陷

1. **线程 ID 不一致**：原 `_run_pipeline` 给核赔步骤用 `user_x_session_y_step1`，confirm 用 `adjudication_{id}`，断点对不上。已在 Orchestrator 内覆盖为 `adjudication_{id}`。
2. **降级仍继续下一步**：原逻辑只看 `success`，而 `with_retry` 的降级返回 `success=True`。已增加 `fallback_used` 终止条件。
3. **详情接口竞态**：GET 从核赔状态推导出 `awaiting_review` 时，`pipeline_runs.adjudication_id` 可能还没落库。已回退取 `claim_adjudications.id`。

### 10.4 边界

- 统一入口 `multi_agent` 仍只回卡片；Pipeline 走独立接口，因为聊天协议塞不进 multipart。
- Pipeline 停在 `pending_review`，不自动发布；发布仍由核赔员 confirm 触发。
- 后端在 Pipeline 执行中被重启，`asyncio` 任务会丢；15 分钟后 GET 兜底判 `failed`，需重新提交（不做断点续跑）。
- “综合分 <60 自动转调查”未做成 Pipeline 独立分支，调查结论由核赔决策树产出。

---

## 11. 品牌更名：ClaimMind → ClaimGuide（2026-11-27）

| 项 | 变更 |
|---|---|
| 产品名 | ClaimMind → ClaimGuide（前端 UI、FastAPI title、MCP Server 名、Prompt、README、docs） |
| 数据库 | `claimmind` → `claimguide`；改名前后备 `pg_dump`（3.2MB） |
| 向量集合 | `claimmind_knowledge` → `claimguide_knowledge`；21 条向量复制到新集合，旧集合保留作备份 |
| 账号邮箱 | `@claimmind.local` → `@claimguide.local`；5 个账号已迁移 |
| 前端包名 | `claimmind-frontend` → `claimguide-frontend` |
| 本地存储键 | `claimmind-token` / `claimmind-user` → `claimguide-token` / `claimguide-user` |
| 保留 | 旧集合 `claimmind_knowledge`、模型训练产物 `training_args.bin` 中的旧名（不影响运行） |

验证：`claimant01@claimguide.local` 登录成功；条款问答 `rag` 0.9382；9 个案件 / 9 张核赔单 / 3 条 Pipeline / 5 个账号全部保留。
