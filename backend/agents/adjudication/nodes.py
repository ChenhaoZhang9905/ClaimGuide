# backend/agents/adjudication/nodes.py

import asyncio
import json
import uuid
from datetime import date, datetime

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.types import interrupt
from sqlalchemy import text

from backend.agents.adjudication.state import (
    AdjudicationState, ClauseMatchResult, RiskFlagReport, RuleCheckResult,
)
from backend.agents.adjudication.prompts import (
    SYSTEM_PROMPT, CLAUSE_MATCH_PROMPT, CLAUSE_MATCH_THINK_PROMPT,
    RISK_ANALYSIS_PROMPT, PRE_REVIEW_SUMMARY_PROMPT,
)
from backend.core.llm_factory import get_llm, get_structured_llm
from backend.core.logger import get_logger
from backend.dependencies import AsyncSessionLocal

logger = get_logger(__name__)

_DEFAULT_RULES = {
    "coverage_limit": 200000.0,
    "deductible": 500.0,
    "payout_ratio": 1.0,
    "reporting_deadline_days": 10,
    "proof_deadline_days": 30,
    "waiting_period_days": 0,
}
_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def _to_float(value, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(str(value)[:10], fmt).date()
        except ValueError:
            continue
    return None


def _as_obj(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _as_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def _build_case_summary(profile: dict) -> str:
    """把案件画像压缩成给 LLM 的摘要。"""
    policy = profile.get("policy") or {}
    lines = [
        f"案件号：{profile.get('case_no', '')}",
        f"险种：{profile.get('claim_type', '')}",
        f"保单：{policy.get('policy_no', '')} {policy.get('product_name', '')}",
        f"保额：{policy.get('coverage_amount', 0)} 元；免赔额：{policy.get('deductible', 0)} 元",
        f"出险日期：{profile.get('incident_date', '')}；报案日期：{profile.get('report_date', '')}",
        f"出险地点：{profile.get('incident_location', '')}",
        f"出险经过：{profile.get('incident_description', '')}",
        f"人员伤亡：{profile.get('injury_description', '') or '无'}",
        f"索赔金额：{profile.get('claimed_amount', 0)} 元",
    ]
    loss_items = profile.get("loss_items") or []
    if loss_items:
        lines.append("损失项目：" + "；".join(
            f"{i.get('item', '')} {i.get('claimed_amount', 0)}元" for i in loss_items[:8]))
    documents = profile.get("documents") or []
    if documents:
        lines.append("已提供单证：" + "、".join(d.get("doc_type", "") for d in documents[:10]))
    missing = profile.get("missing_documents") or []
    if missing:
        lines.append("缺失单证：" + "、".join(str(m) for m in missing[:8]))
    return "\n".join(lines)


async def load_case_node(state: AdjudicationState) -> dict:
    """从 claim_cases / claim_reviews 读取案件画像与初审意见。"""
    review_id = state.get("review_id", "")
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            text("""
                SELECT c.id, c.case_no, c.claimant_id, c.policy_id, c.policy_no,
                       c.claim_type, c.incident_date, c.reported_at, c.claim_amount,
                       c.description, c.status,
                       r.id AS review_id, r.structured_data, r.summary, r.issues
                FROM claim_cases c
                LEFT JOIN claim_reviews r
                       ON r.id = :review_id AND r.case_id = c.id
                WHERE c.id = :case_id AND c.tenant_id = :tenant_id
            """),
            {
                "case_id": state["case_id"],
                "review_id": review_id or None,
                "tenant_id": state["tenant_id"],
            },
        )).mappings().fetchone()

    if not row:
        raise ValueError(f"案件不存在: {state.get('case_id')}")
    if not row["review_id"]:
        raise ValueError("该案件尚无初审报告，请先完成案件智能审核")

    profile = _as_obj(row["structured_data"])
    if not profile:
        profile = {
            "case_no": row["case_no"],
            "claim_type": row["claim_type"],
            "incident_date": row["incident_date"].isoformat() if row["incident_date"] else "",
            "report_date": row["reported_at"].date().isoformat() if row["reported_at"] else "",
            "incident_description": row["description"] or "",
            "claimed_amount": _to_float(row["claim_amount"]),
            "policy": {"policy_no": row["policy_no"] or ""},
            "loss_items": [], "documents": [], "missing_documents": [],
        }
    review_summary = _as_obj(row["summary"])
    review_issues = _as_list(row["issues"])

    logger.info("load_case.done", case_id=row["id"], review_id=row["review_id"])
    return {
        "claimant_id": str(row["claimant_id"]) if row["claimant_id"] else state.get("claimant_id", ""),
        "review_id": str(row["review_id"]),
        "policy_id": str(row["policy_id"]) if row["policy_id"] else state.get("policy_id", ""),
        "case_profile": profile,
        "review_summary": review_summary,
        "structured_output": {"review_issues": review_issues},
    }


async def load_policy_context_node(state: AdjudicationState) -> dict:
    """从 policies / policy_clauses 读取规则配置与条款原文。"""
    async with AsyncSessionLocal() as session:
        policy = (await session.execute(
            text("""
                SELECT id, policy_no, product_name, insurance_type, version,
                       effective_date, expiry_date, rule_config
                FROM policies
                WHERE tenant_id = :tenant_id
                  AND (id::text = :policy_id OR policy_no = :policy_no)
                ORDER BY is_active DESC, effective_date DESC
                LIMIT 1
            """),
            {
                "tenant_id": state["tenant_id"],
                "policy_id": str(state.get("policy_id") or ""),
                "policy_no": state.get("case_profile", {}).get("policy", {}).get("policy_no", "") or "",
            },
        )).mappings().fetchone()

        clauses = []
        if policy:
            clauses = (await session.execute(
                text("""
                    SELECT clause_no, clause_type, title, content
                    FROM policy_clauses
                    WHERE policy_id = :policy_id
                    ORDER BY clause_no
                """),
                {"policy_id": policy["id"]},
            )).mappings().all()

    if policy:
        rules = dict(_DEFAULT_RULES)
        rules.update(_as_obj(policy["rule_config"]))
        context = {
            "policy_id": str(policy["id"]),
            "policy_no": policy["policy_no"],
            "product_name": policy["product_name"],
            "insurance_type": policy["insurance_type"],
            "effective_date": policy["effective_date"].isoformat() if policy["effective_date"] else "",
            "expiry_date": policy["expiry_date"].isoformat() if policy["expiry_date"] else "",
            "rules": rules,
            "clauses": [dict(c) for c in clauses],
        }
    else:
        logger.warning("load_policy_context.no_policy", policy_id=state.get("policy_id"))
        context = {
            "policy_id": "", "policy_no": "", "product_name": "未知产品",
            "insurance_type": state.get("case_profile", {}).get("claim_type", ""),
            "effective_date": "", "expiry_date": "",
            "rules": dict(_DEFAULT_RULES), "clauses": [],
        }

    logger.info("load_policy_context.done",
                policy_no=context["policy_no"], clauses=len(context["clauses"]))
    return {"policy_context": context, "policy_id": context["policy_id"]}


def _run_rule_track(profile: dict, policy_context: dict) -> list[dict]:
    """规则轨：零 LLM，按保单规则做硬约束校验。"""
    rules = policy_context.get("rules", {})
    policy = profile.get("policy") or {}
    incident = _parse_date(profile.get("incident_date"))
    report = _parse_date(profile.get("report_date"))
    effective = _parse_date(policy_context.get("effective_date") or policy.get("effective_date"))
    expiry = _parse_date(policy_context.get("expiry_date") or policy.get("expiry_date"))
    claimed = _to_float(profile.get("claimed_amount"))
    coverage_limit = _to_float(rules.get("coverage_limit"), _to_float(policy.get("coverage_amount"), 200000.0))
    deductible = _to_float(rules.get("deductible"), _to_float(policy.get("deductible")))
    reporting_days = int(_to_float(rules.get("reporting_deadline_days"), 10))
    waiting_days = int(_to_float(rules.get("waiting_period_days"), 0))

    results: list[dict] = []

    # ① 保单效力
    passed = True
    detail = "保单在保险期间内"
    if incident and effective and incident < effective:
        passed, detail = False, f"出险日期 {incident} 早于起保日期 {effective}"
    elif incident and expiry and incident > expiry:
        passed, detail = False, f"出险日期 {incident} 晚于止保日期 {expiry}"
    results.append(RuleCheckResult(
        rule_key="policy_in_force", rule_name="保单效力", passed=passed,
        detail=detail, hard=True).model_dump())

    # ② 报案时效
    if incident and report:
        days = (report - incident).days
        passed = days <= reporting_days
        detail = f"出险后第 {days} 天报案，约定上限 {reporting_days} 天"
    else:
        passed, detail = False, "缺少出险日期或报案日期，无法核验时效"
    results.append(RuleCheckResult(
        rule_key="reporting_timeliness", rule_name="报案时效", passed=passed,
        detail=detail, hard=True).model_dump())

    # ③ 等待期
    if incident and effective:
        elapsed = (incident - effective).days
        passed = elapsed >= waiting_days
        detail = f"起保后第 {elapsed} 天出险，等待期 {waiting_days} 天"
    else:
        passed, detail = True, "等待期规则未启用或日期缺失"
    results.append(RuleCheckResult(
        rule_key="waiting_period", rule_name="等待期", passed=passed,
        detail=detail, hard=True).model_dump())

    # ④ 保险金额上限
    passed = claimed <= coverage_limit
    detail = f"索赔 {claimed} 元，保险金额 {coverage_limit} 元"
    results.append(RuleCheckResult(
        rule_key="claim_within_limit", rule_name="保额上限", passed=passed,
        detail=detail,
        impact_amount=0.0 if passed else round(coverage_limit - claimed, 2),
        hard=False).model_dump())

    # ⑤ 免赔额
    results.append(RuleCheckResult(
        rule_key="deductible", rule_name="免赔额", passed=True,
        detail=f"按约定扣除免赔额 {deductible} 元",
        impact_amount=-deductible, hard=False).model_dump())

    # ⑥ 材料完整性（初审已给出缺失清单）
    missing = profile.get("missing_documents") or []
    results.append(RuleCheckResult(
        rule_key="material_complete", rule_name="材料齐全性", passed=not missing,
        detail="必备单证齐全" if not missing else f"缺失：{'、'.join(str(m) for m in missing[:6])}",
        hard=False).model_dump())

    return results


async def _match_one_clause(clause: dict, case_summary: str) -> dict:
    clause_no = clause.get("clause_no", "")
    clause_type = clause.get("clause_type", "coverage")
    clause_title = clause.get("title", "")
    clause_content = clause.get("content", "")

    think_context = ""
    try:
        think_prompt = CLAUSE_MATCH_THINK_PROMPT.format(
            case_summary=case_summary, clause_no=clause_no,
            clause_title=clause_title, clause_type=clause_type,
            clause_content=clause_content,
        )
        think_resp = await get_llm("adjudication", temperature=0).ainvoke(
            [HumanMessage(content=think_prompt)])
        think_context = f"\n\n【判断前分析】\n{think_resp.content}"
    except Exception as e:
        logger.warning("clause_match.think_failed", clause_no=clause_no, error=str(e))

    prompt = CLAUSE_MATCH_PROMPT.format(
        case_summary=case_summary, clause_no=clause_no, clause_type=clause_type,
        clause_title=clause_title, clause_content=clause_content,
    ) + think_context

    try:
        structured_llm = get_structured_llm("adjudication", ClauseMatchResult)
        result = await structured_llm.ainvoke([
            SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=prompt)])
        if result is None:
            raise ValueError("structured output returned None")
        d = result.model_dump()
        # 条款元信息以 DB 为准
        d.update({"clause_no": clause_no, "clause_title": clause_title,
                  "clause_type": clause_type})
        return d
    except Exception as e:
        logger.warning("clause_match.failed", clause_no=clause_no, error=str(e))
        return {
            "clause_no": clause_no, "clause_title": clause_title,
            "clause_type": clause_type, "applies": False, "score": 50,
            "opinion": "条款匹配失败，需人工复核", "evidence": "",
        }


async def _run_clause_track(profile: dict, policy_context: dict) -> list[dict]:
    """条款匹配轨：LLM 逐条判断，单条失败降级不阻塞整图。"""
    clauses = policy_context.get("clauses") or []
    if not clauses:
        return []
    case_summary = _build_case_summary(profile)
    # 控制单案成本：最多匹配 12 条核心条款
    tasks = [_match_one_clause(c, case_summary) for c in clauses[:12]]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    matched: list[dict] = []
    for clause, result in zip(clauses[:12], results):
        if isinstance(result, Exception):
            logger.warning("clause_track.item_failed",
                           clause_no=clause.get("clause_no"), error=str(result))
            matched.append({
                "clause_no": clause.get("clause_no", ""),
                "clause_title": clause.get("title", ""),
                "clause_type": clause.get("clause_type", "coverage"),
                "applies": False, "score": 50,
                "opinion": "条款匹配失败，需人工复核", "evidence": "",
            })
        else:
            matched.append(result)
    return matched


def _run_amount_track(profile: dict, policy_context: dict, review_summary: dict) -> dict:
    """金额核算轨：确定性计算，与初审建议金额比对。"""
    rules = policy_context.get("rules", {})
    policy = profile.get("policy") or {}
    claimed = _to_float(profile.get("claimed_amount"))
    if claimed <= 0:
        claimed = sum(_to_float(i.get("claimed_amount")) for i in profile.get("loss_items") or [])
    coverage_limit = _to_float(
        rules.get("coverage_limit"),
        _to_float(policy.get("coverage_amount"), 200000.0))
    deductible = _to_float(rules.get("deductible"), _to_float(policy.get("deductible")))
    ratio = _to_float(rules.get("payout_ratio"), 1.0)
    ratio = min(max(ratio, 0.0), 1.0)

    payable = max(0.0, min(claimed, coverage_limit) * ratio - deductible)
    ai_amount = _to_float(review_summary.get("suggested_amount"), payable)
    difference = round(payable - ai_amount, 2)

    reasons = []
    if claimed > coverage_limit:
        reasons.append(f"索赔金额超过保额，按 {coverage_limit} 元封顶")
    if ratio < 1.0:
        reasons.append(f"按 {int(ratio * 100)}% 责任比例赔付")
    if deductible > 0:
        reasons.append(f"扣除免赔额 {deductible} 元")
    if abs(difference) > 1:
        reasons.append(f"与初审建议金额相差 {difference} 元，需核赔员确认")
    reason = "；".join(reasons) or "金额未超保额，免赔额已扣除"

    return {
        "claimed_amount": round(claimed, 2),
        "coverage_limit": round(coverage_limit, 2),
        "deductible": round(deductible, 2),
        "liability_ratio": round(ratio, 2),
        "payable_amount": round(payable, 2),
        "ai_amount": round(ai_amount, 2),
        "difference": difference,
        "reason": reason,
    }


async def run_three_tracks_node(state: AdjudicationState) -> dict:
    """三轨并行：规则轨（同步）、条款匹配轨（LLM 并行）、金额核算轨（同步）。"""
    profile = state.get("case_profile") or {}
    policy_context = state.get("policy_context") or {}

    rule_results = _run_rule_track(profile, policy_context)
    try:
        clause_results = await _run_clause_track(profile, policy_context)
    except Exception as e:
        logger.warning("clause_track.failed", error=str(e))
        clause_results = []
    amount_result = _run_amount_track(profile, policy_context, state.get("review_summary") or {})

    logger.info("run_three_tracks.done",
                rules=len(rule_results), clauses=len(clause_results),
                payable=amount_result["payable_amount"])
    return {
        "rule_results": rule_results,
        "clause_results": clause_results,
        "amount_result": amount_result,
    }


async def aggregate_results_node(state: AdjudicationState) -> dict:
    rule_results = state.get("rule_results", [])
    clause_results = state.get("clause_results", [])
    amount_result = state.get("amount_result") or {}
    review_summary = state.get("review_summary") or {}

    hard_failed = [r for r in rule_results if r.get("hard") and not r.get("passed")]
    failed_keys = {r.get("rule_key") for r in rule_results if not r.get("passed")}

    coverage_scores = [c.get("score", 0) for c in clause_results
                       if c.get("clause_type") == "coverage" and c.get("applies")]
    exclusion_scores = [c.get("score", 0) for c in clause_results
                        if c.get("clause_type") == "exclusion" and c.get("applies")]
    coverage_conf = max(coverage_scores) if coverage_scores else (0 if clause_results else 50)
    exclusion_conf = max(exclusion_scores) if exclusion_scores else 0
    exclusion_hit = exclusion_conf >= 60
    coverage_confirmed = coverage_conf >= 60 and not exclusion_hit

    rule_score = max(0, 100 - 25 * len(hard_failed))
    clause_score = max(0, min(100, coverage_conf - (exclusion_conf if exclusion_hit else 0)))
    overall_score = round(rule_score * 0.5 + clause_score * 0.5, 1)

    ai_amount = _to_float(amount_result.get("payable_amount"))
    claimed = _to_float(amount_result.get("claimed_amount"))
    coverage_limit = _to_float(amount_result.get("coverage_limit"))
    difference = _to_float(amount_result.get("difference"))
    payable = _to_float(amount_result.get("payable_amount"))

    rationale = []
    if "policy_in_force" in failed_keys:
        decision = "reject"
        rationale.append("保单效力校验未通过")
    elif "waiting_period" in failed_keys:
        decision = "reject"
        rationale.append("出险发生在等待期内")
    elif exclusion_hit:
        decision = "reject"
        rationale.append("触发责任免除条款")
    elif "reporting_timeliness" in failed_keys:
        decision = "investigate"
        rationale.append("报案时效超期，需核实延迟原因")
    elif not coverage_confirmed:
        decision = "supplement"
        rationale.append("保险责任尚未确认，需补充责任认定材料")
    elif "material_complete" in failed_keys:
        decision = "supplement"
        rationale.append("关键单证缺失，需补件")
    elif claimed > coverage_limit:
        decision = "partial_pay"
        rationale.append("索赔金额超过保额，按保额封顶后部分赔付")
    elif payable > 0 and abs(difference) / max(payable, 1.0) > 0.2:
        decision = "investigate"
        rationale.append("规则核算金额与初审建议金额差异超过 20%")
    else:
        decision = "pay"
        rationale.append("责任、材料与金额均通过预审")

    if review_summary.get("recommendation") == "investigate" and decision == "pay":
        decision = "investigate"
        rationale.append("初审建议转调查，核赔前需核实")

    pre_review_summary = {
        "rule_score": rule_score,
        "clause_score": clause_score,
        "overall_score": overall_score,
        "ai_decision": decision,
        "ai_amount": round(ai_amount, 2),
        "claimed_amount": round(claimed, 2),
        "coverage_limit": round(coverage_limit, 2),
        "hard_block": bool(hard_failed),
        "exclusion_hit": exclusion_hit,
        "coverage_confirmed": coverage_confirmed,
        "failed_rules": sorted(k for k in failed_keys if k),
        "rationale": rationale,
        "review_recommendation": review_summary.get("recommendation", ""),
        "review_comment": review_summary.get("overall_comment", ""),
        "risk_level": review_summary.get("risk_level", "medium"),
    }

    logger.info("aggregate_results.done", decision=decision, overall_score=overall_score)
    return {"pre_review_summary": pre_review_summary}


def _deterministic_risk_flags(state: AdjudicationState) -> list[dict]:
    flags: list[dict] = []
    for r in state.get("rule_results", []):
        if not r.get("passed"):
            flags.append({
                "tag": r.get("rule_name", "规则未通过"),
                "severity": "high" if r.get("hard") else "medium",
                "description": r.get("detail", ""),
                "evidence": f"规则轨：{r.get('rule_name', '')}",
                "action": "核实" if not r.get("hard") else "转人工",
            })
    for c in state.get("clause_results", []):
        if c.get("clause_type") == "exclusion" and c.get("applies") and c.get("score", 0) >= 60:
            flags.append({
                "tag": "责任免除",
                "severity": "high",
                "description": f"条款 {c.get('clause_no')} 可能触发责任免除：{c.get('opinion', '')}",
                "evidence": f"{c.get('clause_no')} {c.get('clause_title')}；{c.get('evidence', '')}",
                "action": "转人工",
            })
    amount = state.get("amount_result") or {}
    if _to_float(amount.get("claimed_amount")) > _to_float(amount.get("coverage_limit")):
        flags.append({
            "tag": "金额超限",
            "severity": "high",
            "description": f"索赔 {amount.get('claimed_amount')} 元超过保额 {amount.get('coverage_limit')} 元",
            "evidence": "金额核算轨",
            "action": "按保额封顶并核实",
        })
    if abs(_to_float(amount.get("difference"))) > 1:
        flags.append({
            "tag": "金额差异",
            "severity": "medium",
            "description": amount.get("reason", ""),
            "evidence": "金额核算轨",
            "action": "核赔员确认金额口径",
        })
    return flags


async def assess_risk_node(state: AdjudicationState) -> dict:
    deterministic = _deterministic_risk_flags(state)
    profile = state.get("case_profile") or {}
    review_issues = (state.get("structured_output") or {}).get("review_issues", [])
    review_issues_text = "\n".join(
        f"- [{i.get('priority', '')}] {i.get('description', '')}（{i.get('location', '')}）"
        for i in review_issues[:10]
    ) or "（无）"

    prompt = RISK_ANALYSIS_PROMPT.format(
        case_summary=_build_case_summary(profile),
        rule_results=json.dumps(state.get("rule_results", []), ensure_ascii=False),
        clause_results=json.dumps(state.get("clause_results", []), ensure_ascii=False),
        amount_result=json.dumps(state.get("amount_result", {}), ensure_ascii=False),
        review_issues=review_issues_text,
    )

    llm_flags: list[dict] = []
    llm_summary = ""
    try:
        structured_llm = get_structured_llm("adjudication", RiskFlagReport)
        report = await structured_llm.ainvoke([
            SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=prompt)])
        if report is not None:
            llm_flags = [f.model_dump() for f in report.risk_flags]
            llm_summary = report.overall_summary
    except Exception as e:
        logger.warning("assess_risk.llm_failed", error=str(e))

    merged: list[dict] = []
    seen: set[str] = set()
    for flag in deterministic + llm_flags:
        key = f"{flag.get('tag', '')}|{flag.get('description', '')[:40]}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(flag)
    merged.sort(key=lambda f: _SEVERITY_ORDER.get(f.get("severity", "low"), 2))

    summary = llm_summary or (
        f"共识别 {len(merged)} 项风险，其中高风险 "
        f"{sum(1 for f in merged if f.get('severity') == 'high')} 项。"
    )
    logger.info("assess_risk.done", flags=len(merged))
    return {"risk_flags": merged, "risk_summary": summary}


async def notify_adjuster_node(state: AdjudicationState) -> dict:
    async with AsyncSessionLocal() as session:
        await session.execute(
            text("""
                UPDATE claim_adjudications
                SET status = 'pending_review',
                    pre_review_summary = :summary,
                    risk_flags = :risk_flags,
                    ai_amount = :ai_amount,
                    updated_at = NOW()
                WHERE id = :adjudication_id
            """),
            {
                "adjudication_id": state["adjudication_id"],
                "summary": json.dumps(state.get("pre_review_summary", {}), ensure_ascii=False),
                "risk_flags": json.dumps(state.get("risk_flags", []), ensure_ascii=False),
                "ai_amount": (state.get("pre_review_summary") or {}).get("ai_amount", 0),
            },
        )
        await session.commit()

    logger.info("notify_adjuster.done", adjudication_id=state["adjudication_id"])
    return {"adjuster_notified": True}


async def adjuster_review_node(state: AdjudicationState) -> dict:
    """
    interrupt(display_data)：
        1. 把预审结果暴露给核赔员（GET 接口可读）
        2. 冻结图执行，State 自动保存到 MemorySaver
    核赔员 POST /confirm 传入 Command(resume=decision) 后从此处续跑。
    """
    profile = state.get("case_profile") or {}
    display_data = {
        "adjudication_id": state["adjudication_id"],
        "case_id": state["case_id"],
        "case_no": profile.get("case_no", ""),
        "claim_type": profile.get("claim_type", ""),
        "pre_review_summary": state.get("pre_review_summary", {}),
        "rule_results": state.get("rule_results", []),
        "clause_results": state.get("clause_results", []),
        "amount_result": state.get("amount_result", {}),
        "risk_flags": state.get("risk_flags", []),
        "risk_summary": state.get("risk_summary", ""),
        "review_summary": state.get("review_summary", {}),
        "message": "请复核 AI 预审结论与风险标记，确认或修改后发布核赔决定。",
        "options": {
            "decisions": ["pay", "partial_pay", "reject", "supplement", "investigate"],
            "actions": ["approve", "modify"],
        },
    }

    adjuster_decision = interrupt(display_data)
    logger.info("adjuster_review.resumed",
                adjudication_id=state["adjudication_id"],
                action=(adjuster_decision or {}).get("action", "unknown"))
    return {"adjuster_decision": adjuster_decision or {}}


async def apply_adjuster_decision_node(state: AdjudicationState) -> dict:
    decision = state.get("adjuster_decision") or {}
    action = decision.get("action", "approve")
    modifications = decision.get("modifications") or []
    pre = state.get("pre_review_summary") or {}

    # 三轨结果展开为逐项条目，作为核赔单明细
    items: list[dict] = []
    for r in state.get("rule_results", []):
        items.append({
            "item_type": "rule", "item_key": r.get("rule_key", ""),
            "item_desc": r.get("rule_name", ""),
            "ai_score": 100 if r.get("passed") else 0,
            "ai_opinion": r.get("detail", ""),
            "ai_evidence": "规则轨",
            "needs_review": not r.get("passed"),
            "ai_raw_result": r,
        })
    for c in state.get("clause_results", []):
        items.append({
            "item_type": "clause", "item_key": c.get("clause_no", ""),
            "item_desc": f"{c.get('clause_no', '')} {c.get('clause_title', '')}",
            "ai_score": c.get("score", 0),
            "ai_opinion": c.get("opinion", ""),
            "ai_evidence": c.get("evidence", ""),
            "needs_review": c.get("score", 0) < 60 or (
                c.get("clause_type") == "exclusion" and c.get("applies")),
            "ai_raw_result": c,
        })
    amount = state.get("amount_result") or {}
    items.append({
        "item_type": "amount", "item_key": "amount_calculation",
        "item_desc": "赔付金额核算",
        "ai_score": 100 if abs(_to_float(amount.get("difference"))) <= max(
            1.0, _to_float(amount.get("payable_amount")) * 0.2) else 60,
        "ai_opinion": amount.get("reason", ""),
        "ai_evidence": json.dumps(amount, ensure_ascii=False),
        "needs_review": abs(_to_float(amount.get("difference"))) > 1,
        "ai_raw_result": amount,
    })

    for item in items:
        item["final_score"] = item["ai_score"]
        item["reviewer_comment"] = ""

    if action == "modify" and modifications:
        index = {(i["item_type"], i["item_key"]): i for i in items}
        for mod in modifications:
            key = (mod.get("item_type", ""), mod.get("item_key", ""))
            if key not in index:
                continue
            target = index[key]
            if "final_score" in mod:
                target["final_score"] = int(mod["final_score"])
            if "comment" in mod:
                target["reviewer_comment"] = mod["comment"]

    ai_amount = _to_float(pre.get("ai_amount"))
    approved_amount = _to_float(decision.get("approved_amount"), ai_amount)
    approved_amount = max(0.0, min(approved_amount, _to_float(amount.get("claimed_amount"))))
    final_decision = decision.get("decision") or pre.get("ai_decision", "investigate")
    if final_decision not in ("pay", "partial_pay", "reject", "supplement", "investigate"):
        final_decision = "investigate"

    final_result = {
        "adjudication_id": state["adjudication_id"],
        "case_id": state["case_id"],
        "action": action,
        "decision": final_decision,
        "ai_decision": pre.get("ai_decision"),
        "ai_amount": round(ai_amount, 2),
        "approved_amount": round(approved_amount, 2),
        "overall_score": pre.get("overall_score", 0),
        "reviewed_by": decision.get("adjuster_id", state.get("adjuster_id", "")),
        "comment": decision.get("comment", ""),
        "items": items,
    }
    logger.info("apply_adjuster_decision.done",
                action=action, decision=final_decision, approved_amount=approved_amount)
    return {"final_result": final_result}


async def publish_decision_node(state: AdjudicationState) -> dict:
    final_result = state.get("final_result") or {}
    adjudication_id = state["adjudication_id"]
    items = final_result.get("items", [])

    async with AsyncSessionLocal() as session:
        async with session.begin():
            # 幂等：重复发布时先清空旧明细
            await session.execute(
                text("DELETE FROM claim_adjudication_items WHERE adjudication_id = :aid"),
                {"aid": adjudication_id},
            )
            for item in items:
                await session.execute(
                    text("""
                        INSERT INTO claim_adjudication_items (
                            id, adjudication_id, item_type, item_key, item_desc,
                            ai_score, ai_opinion, ai_evidence, final_score,
                            reviewer_comment, needs_review, ai_raw_result
                        ) VALUES (
                            :id, :adjudication_id, :item_type, :item_key, :item_desc,
                            :ai_score, :ai_opinion, :ai_evidence, :final_score,
                            :reviewer_comment, :needs_review, :ai_raw_result
                        )
                    """),
                    {
                        "id": str(uuid.uuid4()),
                        "adjudication_id": adjudication_id,
                        "item_type": item["item_type"],
                        "item_key": item["item_key"],
                        "item_desc": item.get("item_desc", ""),
                        "ai_score": item.get("ai_score", 0),
                        "ai_opinion": item.get("ai_opinion", ""),
                        "ai_evidence": item.get("ai_evidence", ""),
                        "final_score": item.get("final_score", 0),
                        "reviewer_comment": item.get("reviewer_comment", ""),
                        "needs_review": item.get("needs_review", False),
                        "ai_raw_result": json.dumps(item.get("ai_raw_result"), ensure_ascii=False),
                    },
                )

            await session.execute(
                text("""
                    UPDATE claim_adjudications
                    SET status = 'published',
                        decision = :decision,
                        approved_amount = :approved_amount,
                        ai_amount = :ai_amount,
                        pre_review_summary = :summary,
                        risk_flags = :risk_flags,
                        final_result = :final_result,
                        adjuster_id = NULLIF(:adjuster_id, '')::uuid,
                        updated_at = NOW()
                    WHERE id = :adjudication_id
                """),
                {
                    "adjudication_id": adjudication_id,
                    "decision": final_result.get("decision", "investigate"),
                    "approved_amount": final_result.get("approved_amount", 0),
                    "ai_amount": final_result.get("ai_amount", 0),
                    "summary": json.dumps(state.get("pre_review_summary", {}), ensure_ascii=False),
                    "risk_flags": json.dumps(state.get("risk_flags", []), ensure_ascii=False),
                    "final_result": json.dumps(final_result, ensure_ascii=False),
                    "adjuster_id": final_result.get("reviewed_by", "") or "",
                },
            )
            await session.execute(
                text("""
                    UPDATE claim_cases
                    SET status = 'decided', updated_at = NOW()
                    WHERE id = :case_id
                """),
                {"case_id": state["case_id"]},
            )
            # 若该核赔单来自 Pipeline，同步把 Pipeline 标记为已发布
            await session.execute(
                text("""
                    UPDATE pipeline_runs
                    SET status = 'published', current_step = 'done', updated_at = NOW()
                    WHERE adjudication_id = :adjudication_id
                """),
                {"adjudication_id": adjudication_id},
            )

    logger.info("publish_decision.done",
                adjudication_id=adjudication_id,
                decision=final_result.get("decision"))
    return {
        "published": True,
        "structured_output": {
            "adjudication_id": adjudication_id,
            "case_id": state["case_id"],
            "decision": final_result.get("decision"),
            "approved_amount": final_result.get("approved_amount"),
            "published": True,
        },
    }


if __name__ == '__main__':
    # 单节点调试入口：需先准备 claim_cases / claim_reviews / claim_adjudications 数据
    async def main():
        state = {
            "case_id": "<case_id>",
            "review_id": "<review_id>",
            "adjudication_id": "<adjudication_id>",
            "tenant_id": "tenant_default",
        }
        for node in (load_case_node, load_policy_context_node,
                     run_three_tracks_node, aggregate_results_node, assess_risk_node):
            state.update(await node(state))
        print(json.dumps(state, ensure_ascii=False, indent=2))

    asyncio.run(main())
