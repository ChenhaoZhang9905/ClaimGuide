# backend/agents/claim_review/nodes.py

import asyncio
import json

from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import text

from backend.agents.claim_review.state import (
    ClaimReviewState, ClaimCaseProfile, DimensionScore, IssueList, ClaimReviewSummary,
)
from backend.agents.claim_review.prompts import (
    SYSTEM_PROMPT, EXTRACT_STRUCTURED_PROMPT, DIMENSION_REVIEW_PROMPTS,
    DIAGNOSE_ISSUES_PROMPT, GENERATE_SUMMARY_PROMPT, DIAGNOSE_THINK_PROMPT,
)
from backend.core.llm_factory import get_structured_llm, get_llm
from backend.core.logger import get_logger
from backend.dependencies import AsyncSessionLocal

logger = get_logger(__name__)


# 六维度定义（名称 / 权重 / 评分侧重）。权重之和 = 1.0
SIX_DIMENSIONS = [
    {"key": "material_completeness",     "name": "材料完整性",   "weight": 0.25,
     "focus": "该险种必备单证是否齐全，关键字段是否可核验"},
    {"key": "clause_applicability",      "name": "条款适用性",   "weight": 0.25,
     "focus": "事故情形是否落入保险责任范围，是否触及责任免除条款"},
    {"key": "liability_reasonableness",  "name": "责任认定合理性", "weight": 0.20,
     "focus": "出险经过、事故责任划分与损失之间是否自洽"},
    {"key": "amount_reasonableness",     "name": "金额合理性",   "weight": 0.15,
     "focus": "定损/发票金额与索赔金额、保险金额、免赔额的关系是否合理"},
    {"key": "document_consistency",      "name": "材料一致性",   "weight": 0.10,
     "focus": "日期逻辑、金额交叉、姓名/车牌等关键字段是否一致（只做矛盾检出）"},
    {"key": "timeliness_compliance",     "name": "时效合规",     "weight": 0.05,
     "focus": "报案、查勘、定损时效是否符合监管与合同约定"},
]


# 节点①②：对象存储空跑（保留以对齐生产架构 / 预留对象存储扩展点）
# "文件走对象存储"的生产架构：前端上传 → 存 MinIO → 后端下载 → 解析。
async def upload_document_node(state: ClaimReviewState) -> dict:
    """案件材料已由 API 层写入本地临时目录，此处保留对象存储扩展点。"""
    logger.info("upload_document.skip", review_id=state["review_id"], reason="local_mode")
    return {}


async def download_document_node(state: ClaimReviewState) -> dict:
    """文件已在 local_path，无需下载，直接跳过。"""
    logger.info("download_document.skip", review_id=state["review_id"], reason="local_file_exists")
    return {}


def _sync_extract_text(pdf_path: str) -> dict:
    """同步 PDF 文本提取（线程池中运行）。按阅读顺序重排文本块。"""
    import fitz                                       # PyMuPDF：速度快、精度高
    doc = fitz.open(pdf_path)
    page_count = len(doc)
    all_text_parts = []
    for page in doc:
        blocks = page.get_text("blocks")              # 每块 (x0,y0,x1,y1,text,no,type)
        text_blocks = [b for b in blocks if b[6] == 0]
        if not text_blocks:                           # 扫描件无文本层，跳过（OCR 为前置系统职责）
            continue
        page_width = page.rect.width
        midpoint = page_width / 2

        left_blocks = [b for b in text_blocks if b[0] < midpoint - 20]
        right_blocks = [b for b in text_blocks if b[0] >= midpoint - 20]
        is_two_column = (
            len(left_blocks) >= 2 and len(right_blocks) >= 2
            and len(right_blocks) / max(len(text_blocks), 1) > 0.3
        )
        if is_two_column:
            left_sorted = sorted(left_blocks, key=lambda b: b[1])
            right_sorted = sorted(right_blocks, key=lambda b: b[1])
            page_text = (
                "\n".join(b[4].strip() for b in left_sorted if b[4].strip())
                + "\n"
                + "\n".join(b[4].strip() for b in right_sorted if b[4].strip())
            )
        else:
            sorted_blocks = sorted(text_blocks, key=lambda b: (round(b[1]), b[0]))
            page_text = "\n".join(b[4].strip() for b in sorted_blocks if b[4].strip())
        all_text_parts.append(page_text)

    doc.close()
    raw_text = "\n\n---PAGE BREAK---\n\n".join(all_text_parts)
    return {"raw_text": raw_text, "page_count": page_count}


async def extract_text_node(state: ClaimReviewState) -> dict:
    """异步节点：线程池跑同步解析，避免阻塞事件循环。"""
    pdf_path = state["local_path"]
    try:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, _sync_extract_text, pdf_path)
        raw_text, page_count = result["raw_text"], result["page_count"]
        if len(raw_text.strip()) < 200:
            logger.warning("extract_text.text_too_short", text_length=len(raw_text.strip()))
        logger.info("extract_text.done", page_count=page_count, text_length=len(raw_text))
        return {"raw_text": raw_text, "page_count": page_count}
    except Exception as e:
        logger.error("extract_text.failed", error=str(e))
        raise


async def extract_structured_node(state: ClaimReviewState) -> dict:
    """用 LLM Function Calling 把案件材料提取成结构化案件画像。"""
    raw_text = state["raw_text"]
    text_for_llm = raw_text[:4000] if len(raw_text) > 4000 else raw_text
    prompt = EXTRACT_STRUCTURED_PROMPT.format(case_text=text_for_llm)
    structured_llm = get_structured_llm("claim_review", ClaimCaseProfile)
    structured_dict = None
    for attempt in range(2):                           # 结构化输出偶发返回 None → 判空+重试
        try:
            result = await structured_llm.ainvoke([
                SystemMessage(content=SYSTEM_PROMPT),
                HumanMessage(content=prompt),
            ])
            if result is None:
                raise ValueError("structured output returned None")
            structured_dict = result.model_dump()
            break
        except Exception as e:
            if attempt == 0:
                logger.warning("extract_structured.retry", error=str(e))
                await asyncio.sleep(1)
            else:
                logger.warning("extract_structured.failed", error=str(e))
    if structured_dict is None:
        structured_dict = ClaimCaseProfile(case_no="未能提取").model_dump()   # 降级空结构
    logger.info("extract_structured.done",
                case_no=structured_dict.get("case_no", ""),
                loss_items=len(structured_dict.get("loss_items", [])))
    return {"structured": structured_dict}


async def run_six_dimensions_node(state: ClaimReviewState) -> dict:
    """六维度并行评审：asyncio.gather 同时评，算加权综合分。"""
    raw_text = state["raw_text"]
    structured = state.get("structured") or {}
    structured_summary = _build_structured_summary(structured)

    async def review_one_dimension(dim: dict) -> dict:
        prompt_template = DIMENSION_REVIEW_PROMPTS.get(dim["key"], "")
        if not prompt_template:
            return _empty_dimension_score(dim)
        prompt = prompt_template.format(
            case_text=raw_text[:3000], structured_summary=structured_summary, focus=dim["focus"],
        )
        for attempt in range(2):
            try:
                structured_llm = get_structured_llm("claim_review", DimensionScore)
                result: DimensionScore = await structured_llm.ainvoke([
                    SystemMessage(content=SYSTEM_PROMPT),
                    HumanMessage(content=prompt),
                ])
                d = result.model_dump()
                # 维度名称与权重以代码定义为准，避免模型自行改动评分体系
                d["dimension"], d["weight"], d["key"] = dim["name"], dim["weight"], dim["key"]
                return d
            except Exception as e:
                if attempt == 0:
                    logger.warning("six_dimensions.dimension_retry", dimension=dim["name"], error=str(e))
                    await asyncio.sleep(1)
                else:
                    logger.warning("six_dimensions.dimension_failed", dimension=dim["name"], error=str(e))
                    return _empty_dimension_score(dim)

    tasks = [review_one_dimension(dim) for dim in SIX_DIMENSIONS]
    dimension_scores = await asyncio.gather(*tasks)

    weighted_score = sum(d["score"] * d["weight"] for d in dimension_scores)
    logger.info("six_dimensions.done", weighted_score=round(weighted_score, 2),
                scores={d["key"]: d["score"] for d in dimension_scores})
    return {"dimension_scores": list(dimension_scores), "weighted_score": round(weighted_score, 2)}


def _build_structured_summary(structured: dict) -> str:
    """把结构化案件数据浓缩成几行摘要，供评审使用（省 token）。"""
    lines = []
    if structured.get("case_no"):
        lines.append(f"案件号：{structured['case_no']}")
    if structured.get("claimant_name"):
        lines.append(f"报案人：{structured['claimant_name']}")
    policy = structured.get("policy") or {}
    if policy.get("product_name") or policy.get("policy_no"):
        lines.append(
            f"保单：{policy.get('policy_no', '')} {policy.get('product_name', '')}"
            f"（保额 {policy.get('coverage_amount', 0)} 元，免赔额 {policy.get('deductible', 0)} 元）"
        )
    if structured.get("claim_type"):
        lines.append(f"险种：{structured['claim_type']}")
    if structured.get("incident_date"):
        lines.append(f"出险日期：{structured['incident_date']}；报案日期：{structured.get('report_date', '')}")
    if structured.get("claimed_amount"):
        lines.append(f"索赔金额：{structured['claimed_amount']} 元")
    if structured.get("loss_items"):
        items = [f"{i.get('item', '')}（{i.get('claimed_amount', 0)}元）"
                 for i in structured["loss_items"][:6]]
        lines.append(f"损失项目：{len(structured['loss_items'])} 项（{'、'.join(items)}）")
    if structured.get("documents"):
        lines.append(f"已提供单证：{len(structured['documents'])} 份")
    if structured.get("missing_documents"):
        lines.append(f"缺失单证：{'、'.join(structured['missing_documents'][:6])}")
    return "\n".join(lines) if lines else "（结构化提取失败，请基于原文评审）"


def _empty_dimension_score(dim: dict) -> dict:
    """维度评审失败时的降级结果。"""
    return {"key": dim["key"], "dimension": dim["name"], "score": 50, "weight": dim["weight"],
            "issues": ["该维度评审失败，建议人工复核"], "suggestions": []}


async def diagnose_issues_node(state: ClaimReviewState) -> dict:
    """汇总维度问题 → Think 前置推理 → 结构化生成问题清单 → 按优先级排序。"""
    dimension_scores = state.get("dimension_scores", [])
    raw_text = state["raw_text"]
    structured = state.get("structured") or {}

    all_raw_issues = []
    for dim in dimension_scores:
        for issue_text in dim.get("issues", []):
            all_raw_issues.append(f"[{dim['dimension']}] {issue_text}")
    raw_issues_text = "\n".join(f"- {i}" for i in all_raw_issues) or "（暂无）"

    reasoning_trace = ""                              # Think 前置推理（可失败）
    try:
        dimension_scores_summary = "\n".join(
            f"- {d['dimension']}：{d['score']}分 — 问题：{', '.join(d.get('issues', [])[:2])}"
            for d in dimension_scores
        )
        think_prompt = DIAGNOSE_THINK_PROMPT.format(
            dimension_scores_summary=dimension_scores_summary, raw_issues=raw_issues_text)
        think_llm = get_llm("claim_review", temperature=0)
        think_resp = await think_llm.ainvoke([HumanMessage(content=think_prompt)])
        reasoning_trace = think_resp.content
    except Exception as e:
        logger.warning("diagnose_think.failed", error=str(e))

    think_context = f"\n\n【诊断前宏观分析】\n{reasoning_trace}" if reasoning_trace else ""

    # 宏观分析放在提示词末尾，贴近生成点，避免被长上下文稀释
    prompt = DIAGNOSE_ISSUES_PROMPT.format(
        case_text=raw_text[:3000],
        structured_summary=_build_structured_summary(structured),
        raw_issues=raw_issues_text,
    ) + think_context

    try:
        structured_llm = get_structured_llm("claim_review", IssueList)
        result: IssueList = await structured_llm.ainvoke([
            SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=prompt)])
        issues = [item.model_dump() for item in result.items]
    except Exception as e:
        logger.warning("diagnose_issues.failed", error=str(e))
        issues = [
            {"priority": "medium", "dimension": dim["dimension"], "description": issue,
             "location": "案件材料全文", "suggestion": "请核赔员人工复核该问题"}
            for dim in dimension_scores for issue in dim.get("issues", [])
        ]

    priority_order = {"high": 0, "medium": 1, "low": 2}
    issues.sort(key=lambda x: priority_order.get(x.get("priority", "low"), 2))
    logger.info("diagnose_issues.done", total=len(issues),
                high=sum(1 for i in issues if i.get("priority") == "high"))
    return {"issues": issues}


async def generate_summary_node(state: ClaimReviewState) -> dict:
    """综合案件画像、评分、问题，生成初审建议（赔付/补件/调查）。"""
    structured = state.get("structured") or {}
    dimension_scores = state.get("dimension_scores", [])
    issues = state.get("issues", [])
    weighted_score = state.get("weighted_score", 0.0)

    high_issues = [i["description"] for i in issues if i.get("priority") == "high"][:5]
    high_issues_text = "\n".join(f"- {i}" for i in high_issues) or "（无高优先级问题）"
    scores_text = "\n".join(
        f"- {d['dimension']}：{d['score']}分（权重{int(d['weight'] * 100)}%）" for d in dimension_scores)

    prompt = GENERATE_SUMMARY_PROMPT.format(
        structured_summary=_build_structured_summary(structured),
        scores_summary=scores_text,
        weighted_score=round(weighted_score, 1),
        high_issues=high_issues_text,
        claim_type=structured.get("claim_type", "车险"),
    )
    structured_llm = get_structured_llm("claim_review", ClaimReviewSummary)
    summary_dict = None
    for attempt in range(2):
        try:
            result = await structured_llm.ainvoke([
                SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=prompt)])
            if result is None:
                raise ValueError("structured output returned None")
            summary_dict = result.model_dump()
            break
        except Exception as e:
            if attempt == 0:
                logger.warning("generate_summary.retry", error=str(e))
                await asyncio.sleep(1)
            else:
                logger.warning("generate_summary.failed", error=str(e))
    if summary_dict is None:
        summary_dict = {                              # 降级默认意见：材料不足时建议补件
            "recommendation": "supplement" if weighted_score < 60 else "investigate",
            "suggested_amount": 0.0,
            "risk_level": "medium",
            "key_findings": ["AI 初审意见生成失败，请人工复核材料"],
            "next_actions": ["核赔员逐项复核材料完整性、条款适用性与金额依据"],
            "overall_comment": f"综合评分 {round(weighted_score, 1)} 分，请参考各维度详细反馈。",
        }
    logger.info("generate_summary.done",
                recommendation=summary_dict.get("recommendation"),
                suggested_amount=summary_dict.get("suggested_amount"))
    return {"summary": summary_dict}


async def save_results_node(state: ClaimReviewState) -> dict:
    """把完整结果写入 claim_reviews（JSONB 字段）。"""
    review_id = state["review_id"]

    structured_output = {
        "review_id": review_id,
        "case_id": state.get("case_id"),
        "claimant_id": state["claimant_id"],
        "structured": state.get("structured"),
        "weighted_score": state.get("weighted_score", 0),
        "dimension_scores": state.get("dimension_scores", []),
        "issues": state.get("issues", []),
        "summary": state.get("summary"),
    }

    async with AsyncSessionLocal() as session:
        try:
            await session.execute(
                text("""
                    UPDATE claim_reviews
                    SET structured_data = :structured_data,
                        scores          = :scores,
                        issues          = :issues,
                        summary         = :summary,
                        status          = 'done',
                        updated_at      = NOW()
                    WHERE id = :review_id
                """),
                {
                    "structured_data": json.dumps(state.get("structured"), ensure_ascii=False),
                    "scores": json.dumps(
                        {"dimension_scores": state.get("dimension_scores", []),
                         "weighted_score": state.get("weighted_score", 0)},
                        ensure_ascii=False),
                    "issues": json.dumps(state.get("issues", []), ensure_ascii=False),
                    "summary": json.dumps(state.get("summary"), ensure_ascii=False),
                    "review_id": review_id,
                },
            )
            await session.commit()
            logger.info("save_results.db_written", review_id=review_id)
        except Exception as e:
            await session.rollback()
            logger.error("save_results.db_failed", error=str(e))
            raise

    return {"fallback_used": False, "structured_output": structured_output}


if __name__ == "__main__":
    async def main():
        state = {"local_path": "samples/sample_claim.pdf"}
        result = await extract_text_node(state)
        state.update(result)
        result = await extract_structured_node(state)
        state.update(result)
        result = await run_six_dimensions_node(state)
        state.update(result)
        result = await diagnose_issues_node(state)
        state.update(result)
        result = await generate_summary_node(state)
        state.update(result)
        print(state)

    asyncio.run(main())
