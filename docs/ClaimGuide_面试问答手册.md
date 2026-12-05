# ClaimGuide 面试问答手册

> 用法：先背 §0 的三句话；再按 Agent 过 §2–§5，每个 Agent 末尾的「追问」是最可能被问到的；
> §7 是**不能吹的清单**，面试前务必看一遍。
>
> 所有结论以当前代码为准，不以简历或早期设计稿为准。

---

## 0. 三句话定位

1. 理赔是文档密集型业务，我做的是「读得全、判得一致」的**决策辅助层**，不做 OCR、不做影像反欺诈、不自动赔付。
2. 四个 Agent 按任务的**时间特征**选四种图：单请求流式、后台异步、跨请求挂起、跨多轮状态机。
3. 模型只出建议，赔付决定必须人签；`interrupt/resume` 是合规设计，不是技术炫技。

---

## 1. 四个 Agent 速记表

| Agent | 一句话功能 | 输入 | 输出 | 图特征 | 生命周期 |
|---|---|---|---|---|---|
| 条款问答 QA | 条款库 RAG，答案带出处 | 问题 + tenant + 可选 policy | 答案 + 条款出处 + 置信度 | 10 节点、3 条件边 | 单请求内流式 |
| 案件初审 Claim Review | 案件材料六维初审 | PDF + 险种 + 保额 | 202 + 六维分/问题/建议 | 8 节点、无分支 | 后台异步 30–60s |
| 核赔决策 Adjudication | 三轨预审 + 人工终审 | review_id | 202 → pending_review → published | 9 节点、1 个 interrupt | 跨请求挂起 |
| 理赔引导 Guidance | 多轮引导补齐信息与单证 | 险种 + 可选案件/报告 | 阶段回复 + 引导报告 | 7 节点、1 条件边 | 跨多轮对话 |

> 一句话记住区别：**QA 流式、Review 异步、Adjudication 挂起、Guidance 状态机。**

---

## 2. 条款问答 Agent

### 2.1 60 秒讲清

核赔员查条款平均 15 分钟，报案人的口语描述又和条款术语对不上（「车停着被撞」vs「停放期间遭受碰撞」）。QA 做三件事：把口语问题改写成条款能检索的形态、用混合检索 + 精排找依据、生成答案时强制附条款号。低置信不硬答，转联网或入待办队列，由资深核赔员补录后形成知识闭环。

### 2.2 流程

```
classify_query（四层分类）
  ├─ GENERAL      → generate_general → save_memory
  ├─ GENERAL_WEB  → web_search → generate_general → save_memory
  ├─ PRECISE      → retrieve
  ├─ VAGUE        → hyde_generate → retrieve
  └─ BROAD        → multi_query_rewrite → retrieve
                          │
                    Top-1 ≥ 0.75 ?
                    ├─ 是 → generate_rag → save_memory
                    ├─ 否 + 联网 → web_search → generate_direct → enqueue_pending
                    └─ 否       → generate_direct → enqueue_pending
```

### 2.3 关键参数

| 项 | 值 |
|---|---|
| 高置信阈值 | Top-1 ≥ 0.75 |
| 召回数 | PRECISE 8 / VAGUE 10 / BROAD 每子查询 4（最多 3 子查询） |
| 混合检索 | BGE-M3 dense + sparse，Milvus WeightedRanker(0.7, 0.3) |
| 精排 | BGE-Reranker CrossEncoder |
| 分类 | 规则 0a/0b → MiniLM 二分类（general 阈值 0.85）→ LLM 策略校正 |
| 记忆 | thread_id + 最近 10 条消息 + ≥10 轮摘要压缩 |

### 2.4 高频追问

**Q1：为什么用 dense + sparse 混合，不纯向量？**
条款问题有两类信号：语义相似（「车停着被撞」↔「停放期间遭受碰撞」）和精确术语/条款号（「3.3 免赔额」「发动机进水」）。纯 dense 对条款号、专有名词不敏感，sparse 补关键词召回；两路在 Milvus 服务端融合后再精排。

**Q2：HyDE 和 Multi-Query 的区别？**
HyDE 用于 VAGUE：问题太短/太口语，先让 LLM 生成一段「假设的条款原文」，用假设文档的向量去检索，解决 query 与 document 语义空间不对齐。
Multi-Query 用于 BROAD：问题太宽（「车险都保什么」），拆成最多 3 个子查询并行检索，合并去重。一个扩语义，一个拆范围。

**Q3：0.75 阈值怎么定的？**
精排 Top-1 分数的经验阈值，属于业务参数，不是模型输出。取高一点是「宁可多走一次直答，也不让模型拿不相关条款硬编」；可按业务调。

**Q4：怎么保证答案有出处？**
chunk metadata 带 `source_name`（文档 > 章节 > 条款号）、`policy_id`、`chunk_index`；RAG prompt 强制每条结论标注条款号；`sources` 从精排结果去重后返回前端。保险监管对解释性有硬要求，可溯源是合规刚需。

**Q5：低置信怎么处理？**
允许联网时先搜监管新规，再带网页上下文直答（`web_augmented`）；否则直答（`llm_direct`）并在末尾加「条款库暂无直接依据」；同时写入 `knowledge_pending_queue`，由核赔员补录解读，补录后嵌入回 Milvus，同类问题可直接命中。

**Q6：多轮记忆怎么控 token？**
`thread_id = user_{uid}_session_{sid}`；只取最近 10 条消息进 prompt；≥10 轮触发摘要压缩写 `qa_sessions.summary`，下一轮把摘要注入 system message。

**Q7：分类为什么要四层？**
成本从低到高：规则（0）→ MiniLM（本地 CPU）→ LLM（1 次调用）。规则能拦掉的就不调模型；MiniLM 的 general 阈值 0.85 偏高，宁可判成 specialized 多走一次 RAG，也不要把条款问题交给模型自由发挥。

**Q8：知识库更新怎么保证幂等？**
按 `document_id` 先删后插；chunk id = md5(document_id + chunk_index + content[:50])，内容不变 id 不变；同一产品的新版本用不同 document_id/version，检索按 `policy_id` 过滤。

### 2.5 容易答错的点

- **「80% 请求零 LLM 分类」没有实测数据**。说「规则优先，比例取决于问法」。
- **没有「按保单起保日期自动选条款版本」的路由**，只有 `policy_id` 过滤。别说自动版本路由。
- **摘要只在 ≥10 轮触发**，不是每轮落库。
- 知识闭环今天已修复，可以说「补录后同类问题可命中」，但要带上验证数据（0.28 → 0.9999）。

---

## 3. 案件初审 Agent

### 3.1 60 秒讲清

一次初审要读报案文本 + 多份单证，判断材料齐不齐、责任成不成立、金额合不合理。这是 30–60 秒的长任务，HTTP 长连接扛不住，所以用 202 + 后台任务 + 前端轮询。图是八节点直线：解析 PDF → LLM 结构化画像 → 六维并行评分 → 问题诊断 → 初审意见 → 落库。六维权重由代码定义，不交模型猜。

### 3.2 流程

```
upload_document（占位）
  → download_document（占位）
  → extract_text（PyMuPDF，线程池）
  → extract_structured（ClaimCaseProfile）
  → run_six_dimensions（6 路 gather）
  → diagnose_issues（先 Think 宏观分析，再结构化诊断）
  → generate_summary（pay/partial_pay/reject/supplement/investigate）
  → save_results
```

### 3.3 六维

| 维度 | 权重 | 依据 |
|---|---|---|
| 材料完整性 | 0.25 | 险种必备单证 |
| 条款适用性 | 0.25 | 责任条款 + 免责排查 |
| 责任认定合理性 | 0.20 | 经过、责任划分、损失是否自洽 |
| 金额合理性 | 0.15 | 定损/发票 vs 索赔/保额/免赔 |
| 材料一致性 | 0.10 | 日期、金额、姓名/车牌交叉（只做矛盾检出） |
| 时效合规 | 0.05 | 报案、查勘、定损时效 |

### 3.4 高频追问

**Q1：为什么用 202 + 轮询，不用 SSE？**
初审是 30–60 秒长任务，且要落库、可离开页面、可重试；SSE 适合 token 级流式，不适合长任务状态管理。202 + review_id + 轮询把任务生命周期交给数据库，前端刷新/切页不丢。

**Q2：六维怎么防模型瞎编？**
每维 prompt 给「材料原文 + 结构化摘要 + 该维 focus」，输出 `score/issues/suggestions` 的结构化对象；维度名和权重由代码覆盖，模型改不了；问题要求定位到具体单证/字段；综合分由代码加权，不让模型算。

**Q3：单维失败怎么办？**
单维内部重试 1 次（间隔 1s）；仍失败记 50 分 + 「该维度评审失败，建议人工复核」，不阻塞整案。

**Q4：权重为什么这么定？**
材料完整性和条款适用性各 0.25，是「能不能赔」的前置；责任认定 0.20；金额 0.15；一致性 0.10（只做矛盾检出，不做欺诈定性）；时效 0.05。权重来自核赔初审表的关注度，不是模型拟合。

**Q5：怎么防重复提交/超时？**
上传即建 review_id，状态 processing；后台任务强引用防 GC；done_callback 异常落 failed；查询时 processing 超 10 分钟判 failed，可重提；前端 5s 轮询，done/failed 停止。

**Q6：为什么前两个节点是空跑？**
`upload_document` / `download_document` 是对齐生产对象存储架构的扩展点；当前文件已在 API 层落本地临时目录，节点直接 skip。诚实说「结构占位，不是有效计算」。

**Q7：材料一致性是不是反欺诈？**
不是。只做日期逻辑、金额交叉、姓名/车牌等矛盾检出，输出「疑点」转人工；不做欺诈定性、不做影像/图谱。

**Q8：30–60 秒花在哪？**
结构化抽取 1 次 LLM + 六维 6 路并行 + 诊断 1 次 Think + 1 次结构化诊断 + 总结 1 次；主要耗时在 LLM 并发和 PDF 文本抽取。本地样例实测约 30 秒。

### 3.5 容易答错的点

- 八节点里**两个是占位**，别说「八个节点都在干活」。
- 「平均 45 秒」「复核返工率 8%」不是生产实测，别当成已达成指标。
- 「Think 前置」是真的：`diagnose_issues` 先跑一次宏观分析，再结构化诊断。
- **每维只看 `raw_text[:3000]`**，长材料会丢尾部；生产应按维度裁剪相关段落。这是一个可以主动说的局限。

---

## 4. 核赔决策 Agent

### 4.1 60 秒讲清

核赔不是「再算一遍分」，而是三条独立证据链：规则轨做硬约束（保额、免赔、时效、保单效力），条款轨用 LLM 判断责任/免责，金额轨做确定性核算。三轨汇总成预审建议后，图在 `interrupt()` 挂起，核赔员确认或修改，`Command(resume)` 从断点续跑，重算并发布。模型不碰钱，签字权在人。

### 4.2 流程

```
load_case → load_policy_context
  → run_three_tracks（规则 / 条款 / 金额，return_exceptions=True）
  → aggregate_results（决策树，硬约束一票否决）
  → assess_risk（规则兜底 + LLM 归并）
  → notify_adjuster（status=pending_review）
  → adjuster_review（interrupt 挂起）
  → apply_adjuster_decision（合并人工修改，重算）
  → publish_decision（写 17 条明细 + case=decided）
```

### 4.3 决策树顺序

1. 保单失效 → `reject`
2. 等待期内出险 → `reject`
3. 免责条款命中（置信度 ≥60）→ `reject`
4. 报案时效超期 → `investigate`
5. 保险责任未确认 → `supplement`
6. 关键单证缺失 → `supplement`
7. 索赔额 > 保额 → `partial_pay`（按保额封顶）
8. 核算额与初审建议差 >20% → `investigate`
9. 以上都不触发 → `pay`
10. 初审建议 `investigate` 且当前是 `pay` → 覆盖为 `investigate`

### 4.4 高频追问

**Q1：为什么必须 HitL？**
监管要求赔付决定人工复核签章；模型不碰钱。`interrupt` 把图冻结，核赔员确认后 `resume`，决定权在人。这不是技术选择，是责任边界。

**Q2：interrupt 怎么跨请求？**
图编译时绑定 checkpointer；`thread_id = adjudication_{id}`；interrupt 时状态写入 `checkpoints`；confirm 接口用 `Command(resume=decision)` 从同一 thread_id 续跑。今天已从 MemorySaver 换成 PostgresSaver，重启后仍能恢复（实测：8 条断点，重启后 confirm 成功）。

**Q3：三轨为什么要分开？**
规则轨是硬约束，零 LLM、可审计；条款轨是语义判断，用 LLM；金额轨是确定性计算。混在一起会丢「可解释」和「可审计」，也无法做一票否决。

**Q4：金额怎么算？2380 怎么来的？**
赔付 = min(核定损失, 保额) × 责任比例 − 免赔额。样例：损失 3200，保额 20 万，责任比例 90%，免赔 500 → 3200×0.9−500 = 2380。

**Q5：规则轨有哪些？**
`policy_in_force` / `reporting_timeliness` / `waiting_period` / `claim_within_limit` / `deductible` / `material_complete`，共 6 条。

**Q6：AI 和人工不一致怎么办？**
confirm 支持 `approve` / `modify`；modify 可逐项改分数、改免责认定、改金额；`apply_adjuster_decision` 合并后重算，`publish_decision` 写 `claim_adjudication_items`（`ai_score` / `final_score` / `reviewer_comment`）留痕。

**Q7：单轨失败怎么办？**
`return_exceptions=True`，单轨异常降级为空结果；决策树跳过对应分支（例如金额轨空 → 不做金额差异判断），不炸整图。

**Q8：为什么 overall_score 不决定结论？**
结论是优先级短路的决策树，硬约束一票否决；`overall_score` 只用于展示/排序。金融场景不能用加权平均把「保单失效」平均掉。

### 4.5 容易答错的点

- **初审建议 `investigate` 只在核赔结论为 `pay` 时覆盖**，会出现「初审建议调查、核赔结论补件」的口径不一致。被问到要承认，并说改进方向：让 `investigate` 覆盖所有非拒赔结论。
- 「审核工作量下降 70%」是估算，不是实测。
- 条款轨是**每条一个 LLM 调用**，30 条就是 30 路并发；生产要加限流/批处理，别说「按条分组」是批量。
- `notify_adjuster` 只改数据库状态，没有邮件/IM 推送；核赔员靠工作台轮询。

---

## 5. 理赔引导 Agent

### 5.1 60 秒讲清

报案人不知道该准备什么材料，坐席夜间覆盖不足。引导用五阶段状态机推进：受理 → 事实采集 → 单证准备 → 流程告知 → 生成报告。每阶段有最小/最大轮数，避免一句话被草率推进；回答质量分四档，模糊就换问法，单话题追问上限 2 次。

### 5.2 流程

```
load_context → check_stage
                 ├─ finished → generate_report → save_report → save_memory
                 └─ 其他     → evaluate_answer → generate_response → save_memory
```

| 阶段 | 目标 | 最小/最大轮数 | 推进条件 |
|---|---|---|---|
| intake | 安抚 + 概况 | 1 / 3 | 满 1 轮 |
| fact_finding | 时间/地点/经过/损失 | 3 / 8 | 事实覆盖 ≥4 项 |
| documents | 按险种核对单证 | 2 / 6 | 必备单证无缺失 |
| process | 后续步骤/时效 | 2 / 4 | 满 2 轮且（满 4 轮或用户表示清楚） |
| finished | 生成报告 | — | 关键词或总轮数上限 30 |

### 5.3 高频追问

**Q1：怎么防止用户一句话被推进？**
每阶段有 min/max 轮数 + 推进条件；不是「LLM 说推进就推进」，`check_stage` 是纯逻辑判定。

**Q2：答非所问怎么办？**
`evaluate_answer` 把回答分 `rich/basic/vague/no_answer`：rich 推进；basic 补一个细节；vague 换问法；no_answer 给示例或跳过。单话题追问上限 2 次。

**Q3：怎么结束？**
关键词（结束引导/不用了/没有问题了）或总轮数到上限；进入 finished 后生成报告并落库。

**Q4：报告里有什么？**
案情摘要、4 个维度评分（信息完整度 35%、单证齐备度 35%、流程理解度 20%、风险意识 10%）、综合准备度、单证核对清单、缺失单证、后续时效、风险提示、下一步建议。

**Q5：和初审怎么联动？**
创建会话时可传 `claim_review_id`，`load_context` 读取结构化案件画像预填，避免重复描述。反向（报告自动建案/触发初审）目前没实现，是下一步。

**Q6：多轮上下文怎么存？**
同一个 PostgresSaver，`thread_id = user_{uid}_session_{sid}`；每轮增量续跑；超 10 轮摘要压缩。

### 5.4 容易答错的点

- **引导 → 初审是单向的**，报告不能自动建案；别说「全自动闭环」。
- 「澄清轮次缩短一半」没有实测数据。
- 报告评分是 LLM 按 4 维打分，没有代码级校验，属于辅助性评估。

---

## 6. 编排与工程化

**Q1：为什么四张图不合成一张？**
生命周期不同：单请求流式、后台异步、跨请求挂起、跨多轮。硬套一张图会在超时、恢复、状态管理上到处打补丁。

**Q2：Orchestrator 三种模式？**
`SINGLE` 单 Agent；`PIPELINE` 多 Agent 串联；`CLARIFY` 意图不明返回追问。路由是规则前置 + LLM 分类。

**Q3：Pipeline 现在能用吗？**
能，但有边界：独立入口 `POST /api/v1/pipelines/claim-process` 接收 PDF，自动跑「初审 → 核赔预审」，停在 `pending_review`，返回 `pipeline_id`；前端在提交页勾选「自动进入核赔」即可。统一入口的 `multi_agent` 仍只返回计划卡片，因为聊天协议塞不进 multipart 文件。实测 45 秒到待确认，确认后 Pipeline 置 `published`。

**Q4：三层容错？**
`retry.py`：最多重试 2 次（1s/3s）→ Agent 级降级（qa 提示、claim_review 转人工、adjudication 保留人工通道）→ 系统兜底。

**Q5：结构化输出怎么保证？**
Pydantic Schema + `with_structured_output(function_calling)`；字段默认值/校验；失败重试；维度名和权重代码覆盖。

**Q6：多租户怎么隔离？**
所有表带 `tenant_id`；Milvus filter `tenant_id`；JWT 里带 `tenant_id`；API 查询都带 `tenant_id` 条件。

**Q7：敏感字段怎么处理？**
目前只有 prompt 层要求「联系电话掩码」，**没有统一的代码级脱敏层**。别说「统一掩码」。要做应在 LLM 调用前做 PII 正则/NER 掩码、响应后还原。

**Q8：可观测性？**
结构化日志（事件名 + 键值对）；**Langfuse 未接入**（env 注释）。别说「全链路 Langfuse」。

---

## 7. 口径清单：能说什么、不能说什么

### 7.1 可以自信说（带验证数据）

| 说法 | 证据 |
|---|---|
| Pipeline 串联 | `POST /pipelines/claim-process`，45 秒到 `awaiting_review`，确认后 `published` |
| 知识闭环 | 补充前 `llm_direct` 0.28 无出处；补充后 `rag` 0.9999，出处第一条是补充解读 |
| 断点持久化 | 停在 `pending_review` 后重启后端，`confirm` 仍能恢复并发布 |
| 核赔失败/卡死可重试 | `retried=true`，16 秒 / 12 秒回到 `pending_review` |

### 7.2 不要吹

| 说法 | 代码现状 | 面试怎么说 |
|---|---|---|
| 统一入口自动跑全流程 | `multi_agent` 仍只回卡片 | 「上传类任务走独立 Pipeline 接口，聊天入口只做路由和卡片」 |
| 条款版本自动路由 | 只有 `policy_id` 过滤 | 「按产品过滤；按起保日期选版本是下一步」 |
| 敏感字段统一掩码 | 只有 prompt 要求 | 「prompt 层约束；代码级脱敏待补」 |
| Langfuse 全链路 | 未接入 | 「结构化日志；Langfuse 预留」 |
| 80% 零 LLM 分类 | 无实测 | 「规则优先，比例取决于问法」 |
| 返工率 8% / 工作量降 70% | 目标值 | 「目标是…；本地样例…」 |
| 平均 45 秒 | 本地样例约 30s | 「样例 30 秒左右」 |
| 综合分 <60 自动转调查 | 未单独实现，调查由核赔决策树给出 | 「调查结论由核赔决策树产出，不是 Pipeline 的独立分支」 |

---

## 8. 三分钟演示脚本

1. **报案人**登录 → 案件审核 → 勾选「自动进入核赔」→ 上传 `samples/claim_auto_sample.pdf` → Pipeline 页显示「初审 → 核赔预审」，约 45 秒停在待人工确认。
2. **核赔员**登录 → 核赔工作台 → 打开待确认 → 看三轨、风险标记 → modify 金额或结论 → 确认发布。
3. **知识库运营** → 待补充问题 → 补录一条解读 → 回问答页问同一问题 → 命中补充解读（置信度 0.99）。
4. （可选）重启后端 → 未确认核赔单仍在 → 证明 PostgresSaver 断点持久化。

---

## 9. 反问面试官

- 你们理赔链路现在的人工介入点在哪？最想先自动化哪一段？
- 条款知识库的版本管理和更新流程是怎样的？
- 模型输出的可解释性/审计要求，目前做到什么粒度？

---

## 10. 一句话收尾

> 「我不做识别、不做反欺诈、不自动赔付；我做的是把条款、案件、单证变成可审计的建议，把签字权留在人手里。」
