# backend/agents/guidance/nodes.py

import asyncio
import json
import uuid

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from sqlalchemy import text

from backend.agents.guidance.prompts import (
    CHECKLIST_GENERATE_PROMPT, CLAIM_TYPE_LABELS, DOCUMENTS_PROMPT,
    EVALUATE_ANSWER_PROMPT, EVALUATE_THINK_PROMPT, FACT_FINDING_PROMPT,
    FACT_TOPICS, GENERATE_REPORT_PROMPT, INTAKE_PROMPT, PROCESS_PROMPT,
    STAGE_TRANSITION_PROMPTS, SYSTEM_PROMPT,
)
from backend.agents.guidance.state import (
    AnswerQuality, ClaimFacts, GuidanceReport, GuidanceStage, GuidanceState,
    InteractionAssessment,
)
from backend.core.llm_factory import get_llm, get_structured_llm
from backend.core.logger import get_logger
from backend.core.memory import (
    build_thread_id, compress_to_summary, should_trigger_summary,
    trim_messages_to_window,
)
from backend.dependencies import AsyncSessionLocal

logger = get_logger(__name__)

DEFAULT_MAX_TURNS = 30
MAX_FOLLOWUP_PER_TOPIC = 2

STAGE_MIN_TURNS = {
    GuidanceStage.INTAKE.value:       1,
    GuidanceStage.FACT_FINDING.value: 3,
    GuidanceStage.DOCUMENTS.value:    2,
    GuidanceStage.PROCESS.value:      2,
}
STAGE_MAX_TURNS = {
    GuidanceStage.INTAKE.value:       3,
    GuidanceStage.FACT_FINDING.value: 8,
    GuidanceStage.DOCUMENTS.value:    6,
    GuidanceStage.PROCESS.value:      4,
}

STAGE_ORDER = [
    GuidanceStage.INTAKE.value,
    GuidanceStage.FACT_FINDING.value,
    GuidanceStage.DOCUMENTS.value,
    GuidanceStage.PROCESS.value,
    GuidanceStage.FINISHED.value,
]

_FACT_LABELS = {
    "policy_no": "保单号",
    "incident_date": "出险时间",
    "incident_location": "出险地点",
    "incident_cause": "出险经过",
    "injury_description": "伤情/就医",
    "loss_description": "损失情况",
    "third_party": "是否涉及第三方",
    "police_reported": "是否报警",
    "emergency_treatment": "是否已就医",
    "notes": "其他补充",
}


def _msg_text(msg: BaseMessage) -> str:
    """安全提取消息文本，兼容 str 和 list（多模态）content。"""
    content = msg.content
    if isinstance(content, list):
        return "".join(
            p.get("text", "") if isinstance(p, dict) else str(p)
            for p in content
        )
    return str(content)


def _claim_label(claim_type: str) -> str:
    return CLAIM_TYPE_LABELS.get(claim_type or "general", "财产险")


def _facts_text(facts: dict) -> str:
    lines = []
    for key, label in _FACT_LABELS.items():
        value = facts.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            value = "是" if value else "否"
        lines.append(f"- {label}：{value}")
    return "\n".join(lines) or "- 暂无"


def _case_context(state: GuidanceState) -> str:
    profile = state.get("case_profile") or {}
    policy = profile.get("policy") or {}
    parts = []
    if profile.get("case_no"):
        parts.append(f"案件号 {profile['case_no']}")
    if profile.get("claim_type"):
        parts.append(f"险种 {_claim_label(profile['claim_type'])}")
    policy_no = state.get("policy_no") or policy.get("policy_no") or profile.get("policy_no")
    if policy_no:
        parts.append(f"保单号 {policy_no}")
    if profile.get("claimed_amount"):
        parts.append(f"索赔金额 {profile['claimed_amount']} 元")
    if profile.get("incident_description"):
        parts.append(f"案情：{profile['incident_description']}")
    return "；".join(parts) or "（尚未关联案件）"


def _required_docs(checklist: list[dict]) -> list[dict]:
    return [c for c in checklist
            if c.get("stage") == GuidanceStage.DOCUMENTS.value and c.get("required", True)]


def _optional_docs(checklist: list[dict]) -> list[dict]:
    return [c for c in checklist
            if c.get("stage") == GuidanceStage.DOCUMENTS.value and not c.get("required", True)]


def _norm(text_value: str) -> str:
    return str(text_value or "").strip().lower().replace(" ", "")


def _missing_docs(checklist: list[dict], provided: list[str]) -> list[str]:
    provided_norm = [_norm(p) for p in provided if p]
    missing = []
    for item in _required_docs(checklist):
        name = item.get("content", "")
        n = _norm(name)
        if not n:
            continue
        matched = any(n in p or p in n for p in provided_norm if p)
        if not matched:
            missing.append(name)
    return missing


def _facts_coverage(facts: dict, claim_type: str) -> int:
    """已覆盖的关键事实维度数（0-6），用于判断是否可以推进阶段。"""
    score = 0
    if facts.get("incident_date"):
        score += 1
    if facts.get("incident_location"):
        score += 1
    if facts.get("incident_cause"):
        score += 1
    if facts.get("loss_description") or facts.get("injury_description"):
        score += 1
    if facts.get("third_party") is not None:
        score += 1
    if facts.get("police_reported") is not None or facts.get("emergency_treatment") is not None:
        score += 1
    return score


def _get_last_user_answer(messages: list) -> str:
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            return _msg_text(msg)
    return ""


def _get_last_ai_message(messages: list) -> str:
    for msg in reversed(messages):
        if isinstance(msg, AIMessage):
            return _msg_text(msg)
    return ""


async def _generate_checklist_by_llm(claim_type: str) -> list[dict]:
    """DB 未配置清单时，按险种生成一份兜底清单。"""
    try:
        llm = get_llm("guidance", temperature=0.2)
        prompt = CHECKLIST_GENERATE_PROMPT.format(claim_type_label=_claim_label(claim_type))
        response = await llm.ainvoke([HumanMessage(content=prompt)])
        content = _msg_text(response).strip()
        if "```" in content:
            for part in content.split("```"):
                stripped = part.strip()
                if stripped.startswith("json"):
                    stripped = stripped[4:].strip()
                if stripped.startswith("["):
                    content = stripped
                    break
        items = json.loads(content)
        result = []
        for i, item in enumerate(items):
            if not isinstance(item, dict) or not item.get("content"):
                continue
            result.append({
                "id": f"llm_{i}",
                "stage": item.get("stage", GuidanceStage.DOCUMENTS.value),
                "content": item["content"],
                "required": bool(item.get("required", True)),
                "tags": item.get("tags", []),
            })
        logger.info("guidance.checklist_generated", count=len(result), claim_type=claim_type)
        return result
    except Exception as e:
        logger.warning("guidance.checklist_generation_failed", error=str(e))
        return []


async def load_context_node(state: GuidanceState) -> dict:
    """每轮第一个节点：首轮初始化并加载案件/清单，非首轮刷新摘要。"""
    user_id = state.get("user_id") or ""
    session_id = state.get("session_id") or ""
    if not user_id or not session_id:
        logger.error("guidance.load_context.missing_ids", state_keys=list(state.keys()))
        return {}

    thread_id = build_thread_id(user_id, session_id)
    is_first_turn = state.get("total_turn_count", 0) == 0
    updates: dict = {}

    async def _fetch_case() -> dict:
        case_id = state.get("case_id") or ""
        review_id = state.get("claim_review_id") or ""
        if not case_id and not review_id:
            return {}
        try:
            async with AsyncSessionLocal() as s:
                if case_id:
                    row = (await s.execute(
                        text("""
                            SELECT c.case_no, c.claim_type, c.policy_no, c.claim_amount,
                                   c.description, c.incident_date,
                                   r.id AS review_id, r.structured_data, r.summary
                            FROM claim_cases c
                            LEFT JOIN LATERAL (
                                SELECT id, structured_data, summary
                                FROM claim_reviews
                                WHERE case_id = c.id
                                ORDER BY created_at DESC
                                LIMIT 1
                            ) r ON TRUE
                            WHERE c.id = :case_id AND c.tenant_id = :tenant_id
                        """),
                        {"case_id": case_id, "tenant_id": state["tenant_id"]},
                    )).mappings().fetchone()
                else:
                    row = (await s.execute(
                        text("""
                            SELECT c.case_no, c.claim_type, c.policy_no, c.claim_amount,
                                   c.description, c.incident_date,
                                   r.id AS review_id, r.structured_data, r.summary
                            FROM claim_reviews r
                            JOIN claim_cases c ON c.id = r.case_id
                            WHERE r.id = :review_id AND r.tenant_id = :tenant_id
                        """),
                        {"review_id": review_id, "tenant_id": state["tenant_id"]},
                    )).mappings().fetchone()
            if not row:
                return {}
            structured = row["structured_data"]
            if isinstance(structured, str):
                structured = json.loads(structured)
            elif not isinstance(structured, dict):
                structured = {}
            return {
                "case_profile": structured or {
                    "case_no": row["case_no"], "claim_type": row["claim_type"],
                    "policy_no": row["policy_no"], "claimed_amount": float(row["claim_amount"] or 0),
                    "incident_description": row["description"] or "",
                },
                "claim_type": row["claim_type"],
                "policy_no": row["policy_no"] or "",
                "claim_review_id": str(row["review_id"]) if row["review_id"] else "",
            }
        except Exception as e:
            logger.warning("guidance.load_case_failed", error=str(e))
            return {}

    async def _fetch_checklist(claim_type: str) -> list[dict]:
        try:
            async with AsyncSessionLocal() as s:
                rows = (await s.execute(
                    text("""
                        SELECT id, stage, content, required, tags
                        FROM guidance_checklist
                        WHERE tenant_id = :tenant_id AND is_active = TRUE
                          AND (claim_type = :claim_type OR claim_type = 'general')
                        ORDER BY
                            CASE stage
                                WHEN 'intake' THEN 1
                                WHEN 'fact_finding' THEN 2
                                WHEN 'documents' THEN 3
                                WHEN 'process' THEN 4
                                ELSE 5
                            END,
                            required DESC
                    """),
                    {"tenant_id": state["tenant_id"], "claim_type": claim_type},
                )).mappings().all()
            return [
                {
                    "id": str(r["id"]), "stage": r["stage"], "content": r["content"],
                    "required": r["required"],
                    "tags": r["tags"] if isinstance(r["tags"], list) else [],
                }
                for r in rows
            ]
        except Exception as e:
            logger.warning("guidance.checklist_load_failed", error=str(e))
            return []

    async def _fetch_summary() -> str | None:
        try:
            async with AsyncSessionLocal() as s:
                row = (await s.execute(
                    text("SELECT summary FROM guidance_sessions WHERE thread_id = :tid"),
                    {"tid": thread_id},
                )).mappings().fetchone()
            return row["summary"] if row else None
        except Exception as e:
            logger.warning("guidance.summary_load_failed", error=str(e))
            return None

    if is_first_turn:
        claim_type = state.get("claim_type") or "general"
        case_data = await _fetch_case()
        if case_data.get("claim_type"):
            claim_type = case_data["claim_type"]
        if claim_type not in CLAIM_TYPE_LABELS:
            claim_type = "general"

        checklist = await _fetch_checklist(claim_type)
        if not checklist:
            checklist = await _generate_checklist_by_llm(claim_type)
        existing_summary = await _fetch_summary()

        facts = dict(state.get("collected_facts") or {})
        if case_data:
            profile = case_data.get("case_profile") or {}
            loss_items = profile.get("loss_items") or []
            loss_text = "；".join(
                f"{i.get('item', '')} {i.get('claimed_amount', 0)}元"
                for i in loss_items[:8] if i.get("item")
            )
            for key, value in {
                "policy_no": case_data.get("policy_no"),
                "incident_date": profile.get("incident_date"),
                "incident_location": profile.get("incident_location"),
                "incident_cause": profile.get("incident_description"),
                "injury_description": profile.get("injury_description"),
                "loss_description": loss_text,
            }.items():
                if value and not facts.get(key):
                    facts[key] = value

        updates.update({
            "current_stage": GuidanceStage.INTAKE.value,
            "stage_turn_count": 0,
            "total_turn_count": 0,
            "followup_count": 0,
            "max_turns": DEFAULT_MAX_TURNS,
            "last_answer_quality": AnswerQuality.BASIC.value,
            "report": None,
            "should_summarize": False,
            "claim_type": claim_type,
            "checklist": checklist,
            "provided_documents": state.get("provided_documents") or [],
            "collected_facts": facts,
            "missing_documents": _missing_docs(checklist, state.get("provided_documents") or []),
            "missing_info": [],
            "case_profile": case_data.get("case_profile", {}),
            "policy_no": case_data.get("policy_no") or state.get("policy_no", ""),
            "claim_review_id": case_data.get("claim_review_id") or state.get("claim_review_id"),
            "existing_summary": existing_summary,
        })
        logger.info("guidance.load_context.first_turn",
                    claim_type=claim_type, checklist=len(checklist))
    else:
        updates["existing_summary"] = await _fetch_summary()

    return updates


def _next_stage(current: str) -> str:
    try:
        idx = STAGE_ORDER.index(current)
        return STAGE_ORDER[idx + 1] if idx + 1 < len(STAGE_ORDER) else GuidanceStage.FINISHED.value
    except ValueError:
        return GuidanceStage.PROCESS.value


def _check_advance_condition(stage: str, state: GuidanceState, latest_msg: str) -> bool:
    if stage == GuidanceStage.INTAKE.value:
        return True

    if stage == GuidanceStage.FACT_FINDING.value:
        facts = state.get("collected_facts") or {}
        return _facts_coverage(facts, state.get("claim_type", "general")) >= 4

    if stage == GuidanceStage.DOCUMENTS.value:
        required = _required_docs(state.get("checklist", []))
        if not required:
            return True
        return not _missing_docs(state.get("checklist", []),
                                 state.get("provided_documents", []))

    return False


async def check_stage_node(state: GuidanceState) -> dict:
    """纯逻辑阶段推进：判断是否进入下一阶段或结束引导。"""
    current_stage = state.get("current_stage", GuidanceStage.INTAKE.value)
    stage_turns = state.get("stage_turn_count", 0)
    total_turns = state.get("total_turn_count", 0)
    max_turns = state.get("max_turns", DEFAULT_MAX_TURNS)
    messages = state.get("messages", [])

    if current_stage == GuidanceStage.FINISHED.value:
        return {}

    latest_msg = _get_last_user_answer(messages)

    force_end_keywords = ["结束引导", "结束咨询", "不用了", "没有问题了", "到此为止", "先这样"]
    is_forced_end = (
        total_turns >= max_turns - 2
        or any(kw in latest_msg for kw in force_end_keywords)
    )
    if is_forced_end:
        logger.info("guidance.check_stage.forced_finished", total_turns=total_turns)
        return {"current_stage": GuidanceStage.FINISHED.value}

    if current_stage == GuidanceStage.PROCESS.value:
        no_more_keywords = ["没有", "没了", "谢谢", "明白", "清楚", "好的", "可以"]
        if stage_turns >= STAGE_MIN_TURNS[GuidanceStage.PROCESS.value] and (
            stage_turns >= STAGE_MAX_TURNS[GuidanceStage.PROCESS.value]
            or any(kw in latest_msg for kw in no_more_keywords)
        ):
            logger.info("guidance.check_stage.advance", from_stage="process", to_stage="finished")
            return {"current_stage": GuidanceStage.FINISHED.value}
        return {}

    stage_min = STAGE_MIN_TURNS.get(current_stage, 1)
    stage_max = STAGE_MAX_TURNS.get(current_stage, 6)

    should_advance = False
    if stage_turns >= stage_max:
        should_advance = True
    elif stage_turns >= stage_min:
        should_advance = _check_advance_condition(current_stage, state, latest_msg)

    if should_advance:
        next_stage = _next_stage(current_stage)
        logger.info("guidance.check_stage.advance",
                    from_stage=current_stage, to_stage=next_stage)
        return {
            "current_stage": next_stage,
            "stage_turn_count": 0,
            "followup_count": 0,
            "missing_info": [],
        }

    return {}


async def evaluate_answer_node(state: GuidanceState) -> dict:
    """评估本轮回答：信息质量、抽取事实、识别已提供单证。"""
    total_turns = state.get("total_turn_count", 0)
    current_stage = state.get("current_stage", GuidanceStage.INTAKE.value)
    messages = state.get("messages", [])

    # 首轮只有系统占位消息，不做评估
    if total_turns == 0:
        return {
            "last_answer_quality": AnswerQuality.BASIC.value,
            "total_turn_count": 1,
            "stage_turn_count": state.get("stage_turn_count", 0) + 1,
        }

    answer = _get_last_user_answer(messages)
    if not answer.strip() or answer.strip() in ("不知道", "不清楚", "没什么", "不想说"):
        return {
            "last_answer_quality": AnswerQuality.NO_ANSWER.value,
            "total_turn_count": total_turns + 1,
            "stage_turn_count": state.get("stage_turn_count", 0) + 1,
        }

    question = _get_last_ai_message(messages) or "（上一轮问题）"
    answer_text = answer[:800]

    reasoning_trace = ""
    try:
        think_prompt = EVALUATE_THINK_PROMPT.format(
            stage=current_stage, question=question[:300], answer=answer_text,
        )
        think_resp = await get_llm("guidance", temperature=0).ainvoke(
            [HumanMessage(content=think_prompt)])
        reasoning_trace = _msg_text(think_resp).strip()
    except Exception as e:
        logger.warning("guidance.evaluate_think_failed", error=str(e))

    think_context = f"\n\n【评估前分析】\n{reasoning_trace}" if reasoning_trace else ""
    prompt = EVALUATE_ANSWER_PROMPT.format(
        stage=current_stage, question=question[:300], answer=answer_text,
    ) + think_context

    quality = AnswerQuality.BASIC.value
    facts_update: dict = {}
    provided_update: list[str] = []
    missing_info: list[str] = []

    try:
        structured_llm = get_structured_llm("guidance", InteractionAssessment)
        assessment = await structured_llm.ainvoke([
            SystemMessage(content=SYSTEM_PROMPT.format(
                claim_type_label=_claim_label(state.get("claim_type", "general")))),
            HumanMessage(content=prompt),
        ])
        if assessment is None:
            raise ValueError("structured output returned None")

        raw_quality = (assessment.quality or "").strip().lower()
        if raw_quality in {q.value for q in AnswerQuality}:
            quality = raw_quality
        elif "rich" in raw_quality or "充分" in raw_quality:
            quality = AnswerQuality.RICH.value
        elif "vague" in raw_quality or "模糊" in raw_quality:
            quality = AnswerQuality.VAGUE.value
        elif "no_answer" in raw_quality or "未作答" in raw_quality:
            quality = AnswerQuality.NO_ANSWER.value

        new_facts = assessment.facts.model_dump()
        for key, value in new_facts.items():
            if value is None or value == "":
                continue
            if isinstance(value, str) and not value.strip():
                continue
            facts_update[key] = value
        provided_update = [d.strip() for d in assessment.provided_documents if d and d.strip()]
        missing_info = [m.strip() for m in assessment.missing_info if m and m.strip()]
    except Exception as e:
        logger.warning("guidance.evaluate_answer_failed", error=str(e))

    existing_facts = dict(state.get("collected_facts") or {})
    existing_facts.update(facts_update)

    provided = list(state.get("provided_documents") or [])
    for doc in provided_update:
        if not any(_norm(doc) in _norm(p) or _norm(p) in _norm(doc)
                   for p in provided if p):
            provided.append(doc)

    checklist = state.get("checklist", [])
    logger.info("guidance.evaluate_answer.done",
                stage=current_stage, quality=quality,
                facts_updated=len(facts_update), docs=len(provided_update))

    return {
        "last_answer_quality": quality,
        "total_turn_count": total_turns + 1,
        "stage_turn_count": state.get("stage_turn_count", 0) + 1,
        "collected_facts": existing_facts,
        "provided_documents": provided,
        "missing_documents": _missing_docs(checklist, provided),
        "missing_info": missing_info or state.get("missing_info", []),
    }


def _build_system_with_summary(state: GuidanceState) -> str:
    claim_type = state.get("claim_type", "general")
    system = SYSTEM_PROMPT.format(claim_type_label=_claim_label(claim_type))
    system += f"\n\n【案件信息】\n{_case_context(state)}"
    facts_text = _facts_text(state.get("collected_facts") or {})
    if facts_text != "- 暂无":
        system += f"\n\n【已确认事实】\n{facts_text}"
    missing_docs = state.get("missing_documents") or []
    if missing_docs:
        system += "\n\n【仍缺失单证】\n" + "、".join(missing_docs[:8])
    summary = state.get("existing_summary")
    if summary:
        system += f"\n\n【历史对话摘要】\n{summary}"
    return system


def _build_messages(system: str, history: list, current_prompt: str, window: int = 10) -> list:
    result = [SystemMessage(content=system)]
    windowed = trim_messages_to_window(history[:-1], window_size=window)
    for msg in windowed:
        if not isinstance(msg, SystemMessage):
            result.append(msg)
    result.append(HumanMessage(content=current_prompt))
    return result


async def _respond_intake(state: GuidanceState) -> tuple[str, dict]:
    messages = state.get("messages", [])
    claim_type = state.get("claim_type", "general")
    system = _build_system_with_summary(state)
    stage_turns = state.get("stage_turn_count", 0)

    if stage_turns <= 1:
        prompt = INTAKE_PROMPT["opening"].format(
            claim_type_label=_claim_label(claim_type),
            case_context=_case_context(state),
        )
    else:
        prompt = INTAKE_PROMPT["respond"].format(
            answer=_get_last_user_answer(messages)[:600])
    response = await get_llm("guidance", temperature=0.7).ainvoke(
        _build_messages(system, messages, prompt, window=4))
    return _msg_text(response).strip(), {}


async def _respond_fact_finding(state: GuidanceState) -> tuple[str, dict]:
    messages = state.get("messages", [])
    claim_type = state.get("claim_type", "general")
    system = _build_system_with_summary(state)
    facts = state.get("collected_facts") or {}
    quality = state.get("last_answer_quality", AnswerQuality.BASIC.value)
    followup_count = state.get("followup_count", 0)
    updates: dict = {}

    if quality == AnswerQuality.RICH.value and followup_count < MAX_FOLLOWUP_PER_TOPIC:
        last_question = _get_last_ai_message(messages) or "上一个问题"
        prompt = FACT_FINDING_PROMPT["followup"].format(
            topic=last_question[:200],
            answer=_get_last_user_answer(messages)[:600],
            quality=quality,
        )
        updates["followup_count"] = followup_count + 1
    else:
        missing_info = state.get("missing_info") or []
        topics = FACT_TOPICS.get(claim_type, FACT_TOPICS["general"])
        prompt = FACT_FINDING_PROMPT["ask"].format(
            claim_type_label=_claim_label(claim_type),
            facts_text=_facts_text(facts),
            missing_info="\n".join(f"- {m}" for m in missing_info) or "（无）",
            fact_topics="\n".join(f"- {t}" for t in topics),
        )
        updates["followup_count"] = 0

    response = await get_llm("guidance", temperature=0.5).ainvoke(
        _build_messages(system, messages, prompt, window=8))
    return _msg_text(response).strip(), updates


async def _respond_documents(state: GuidanceState) -> tuple[str, dict]:
    messages = state.get("messages", [])
    claim_type = state.get("claim_type", "general")
    system = _build_system_with_summary(state)
    checklist = state.get("checklist", [])
    provided = state.get("provided_documents", [])
    required = _required_docs(checklist)
    optional = _optional_docs(checklist)
    missing = _missing_docs(checklist, provided)
    stage_turns = state.get("stage_turn_count", 0)

    required_text = "\n".join(f"- {d['content']}" for d in required) or "（以保险公司要求为准）"
    if optional:
        required_text += "\n选备：" + "、".join(d["content"] for d in optional)

    if stage_turns <= 1:
        prompt = DOCUMENTS_PROMPT["opening"].format(
            claim_type_label=_claim_label(claim_type),
            required_docs=required_text,
            provided_docs="、".join(provided) or "（尚未确认）",
        )
    else:
        prompt = DOCUMENTS_PROMPT["followup"].format(
            answer=_get_last_user_answer(messages)[:600],
            required_docs=required_text,
            provided_docs="、".join(provided) or "（尚未确认）",
            missing_docs="、".join(missing) or "（无）",
        )

    response = await get_llm("guidance", temperature=0.4).ainvoke(
        _build_messages(system, messages, prompt, window=8))
    return _msg_text(response).strip(), {"missing_documents": missing}


async def _respond_process(state: GuidanceState) -> tuple[str, dict]:
    messages = state.get("messages", [])
    claim_type = state.get("claim_type", "general")
    system = _build_system_with_summary(state)
    stage_turns = state.get("stage_turn_count", 0)

    if stage_turns <= 1:
        prompt = PROCESS_PROMPT["opening"].format(
            claim_type_label=_claim_label(claim_type),
            case_context=_case_context(state),
            missing_docs="、".join(state.get("missing_documents") or []) or "（无）",
        )
    else:
        question = _get_last_user_answer(messages)
        if not question.strip():
            prompt = PROCESS_PROMPT["closing"].format(
                claim_type_label=_claim_label(claim_type),
                missing_docs="、".join(state.get("missing_documents") or []) or "（无）",
            )
        else:
            prompt = PROCESS_PROMPT["respond_question"].format(
                question=question[:400],
                claim_type_label=_claim_label(claim_type),
                facts_text=_facts_text(state.get("collected_facts") or {}),
            )

    response = await get_llm("guidance", temperature=0.5).ainvoke(
        _build_messages(system, messages, prompt, window=6))
    return _msg_text(response).strip(), {}


async def generate_response_node(state: GuidanceState) -> dict:
    """根据当前阶段生成下一轮引导回复。"""
    current_stage = state.get("current_stage", GuidanceStage.INTAKE.value)
    stage_turns = state.get("stage_turn_count", 0)
    messages = state.get("messages", [])

    transition_prefix = ""
    if stage_turns == 1 and current_stage in (
        GuidanceStage.FACT_FINDING.value,
        GuidanceStage.DOCUMENTS.value,
        GuidanceStage.PROCESS.value,
    ):
        transition_prefix = STAGE_TRANSITION_PROMPTS.get(current_stage, "")

    if current_stage == GuidanceStage.INTAKE.value:
        response_text, updates = await _respond_intake(state)
    elif current_stage == GuidanceStage.FACT_FINDING.value:
        response_text, updates = await _respond_fact_finding(state)
    elif current_stage == GuidanceStage.DOCUMENTS.value:
        response_text, updates = await _respond_documents(state)
    elif current_stage == GuidanceStage.PROCESS.value:
        response_text, updates = await _respond_process(state)
    else:
        response_text = "理赔引导已结束，正在为你整理本次引导报告..."
        updates = {}

    if transition_prefix:
        response_text = transition_prefix + "\n\n" + response_text

    updates["messages"] = [AIMessage(content=response_text)]
    updates["should_summarize"] = should_trigger_summary(messages)

    logger.info("guidance.generate_response.done",
                stage=current_stage, response_length=len(response_text))
    return updates


async def generate_report_node(state: GuidanceState) -> dict:
    """生成理赔引导报告：案情摘要、单证核对、流程时效、风险提示。"""
    messages = state.get("messages", [])
    summary = state.get("existing_summary", "")
    claim_type = state.get("claim_type", "general")
    facts = state.get("collected_facts") or {}
    checklist = state.get("checklist", [])
    provided = state.get("provided_documents", [])
    missing = _missing_docs(checklist, provided)

    recent = [m for m in messages[-40:] if isinstance(m, (HumanMessage, AIMessage))]
    conversation_text = "\n".join(
        f"{'引导专员' if isinstance(m, AIMessage) else '报案人'}：{_msg_text(m)}"
        for m in recent
    )

    checklist_lines = []
    for item in checklist:
        if item.get("stage") != GuidanceStage.DOCUMENTS.value:
            continue
        name = item.get("content", "")
        if not item.get("required", True):
            status = "optional"
        elif name in missing:
            status = "missing"
        else:
            status = "provided"
        checklist_lines.append(f"- {name}（{'必备' if item.get('required', True) else '选备'}）：{status}")
    checklist_text = "\n".join(checklist_lines) or "（无清单）"

    prompt = GENERATE_REPORT_PROMPT.format(
        claim_type_label=_claim_label(claim_type),
        case_context=_case_context(state),
        facts_text=_facts_text(facts),
        checklist_text=checklist_text,
        total_turns=state.get("total_turn_count", 0),
        history_summary=summary or "（无历史摘要）",
        conversation=conversation_text[:5000],
    )

    structured_llm = get_structured_llm("guidance", GuidanceReport)
    report_dict = None
    for attempt in range(2):
        try:
            result = await structured_llm.ainvoke([
                SystemMessage(content=SYSTEM_PROMPT.format(
                    claim_type_label=_claim_label(claim_type))),
                HumanMessage(content=prompt),
            ])
            if result is None:
                raise ValueError("structured output returned None")
            report_dict = result.model_dump()
            break
        except Exception as e:
            if attempt == 0:
                logger.warning("guidance.generate_report.retry", error=str(e))
                await asyncio.sleep(1)
            else:
                logger.warning("guidance.generate_report.failed", error=str(e))

    if report_dict is None:
        report_dict = {
            "claim_summary": _case_context(state),
            "dimensions": [],
            "overall_score": 50,
            "documents": [
                {"name": d.get("content", ""), "required": d.get("required", True),
                 "status": "missing" if d.get("content") in missing else "provided",
                 "note": ""}
                for d in _required_docs(checklist)
            ],
            "missing_documents": missing,
            "timeline": [],
            "risk_notes": ["请留意报案时效，尽快补齐单证", "所有赔付以保单条款和核赔结论为准"],
            "strengths": ["已完成理赔引导信息采集"],
            "improvements": [f"补充单证：{m}" for m in missing[:3]],
            "overall_comment": "本次引导已记录现有信息，建议按清单补齐材料后继续推进理赔。本报告不构成赔付承诺。",
            "recommended_topics": ["补齐单证", "配合查勘", "关注核赔进度"],
            "next_step_advice": "优先联系保险公司确认缺失单证的替代方案。",
        }

    overall_score = report_dict.get("overall_score", 0)
    missing_docs = report_dict.get("missing_documents") or missing
    closing_message = (
        "本次理赔引导先到这里，感谢你的配合！\n\n"
        f"**材料准备度：{overall_score} / 100**\n"
        f"仍待补充单证：{'、'.join(missing_docs[:5]) if missing_docs else '暂无'}\n\n"
        f"{report_dict.get('next_step_advice', '')}\n\n"
        "详细清单和流程说明可在理赔引导记录中查看。"
    )

    logger.info("guidance.generate_report.done",
                overall_score=overall_score,
                missing_docs=len(missing_docs))
    return {
        "report": report_dict,
        "messages": [AIMessage(content=closing_message)],
        "structured_output": {
            "session_id": state["session_id"],
            "report": report_dict,
            "total_turns": state.get("total_turn_count", 0),
        },
    }


async def save_report_node(state: GuidanceState) -> dict:
    """把报告写入 guidance_sessions，会话标记 finished。"""
    thread_id = build_thread_id(state["user_id"], state["session_id"])
    report = state.get("report", {})

    async with AsyncSessionLocal() as session:
        try:
            await session.execute(
                text("""
                    UPDATE guidance_sessions
                    SET report = :report,
                        overall_score = :overall_score,
                        status = 'finished',
                        finished_at = NOW(),
                        updated_at = NOW()
                    WHERE thread_id = :thread_id
                """),
                {
                    "report": json.dumps(report, ensure_ascii=False),
                    "overall_score": report.get("overall_score", 0),
                    "thread_id": thread_id,
                },
            )
            await session.commit()
            logger.info("guidance.save_report.done", thread_id=thread_id)
        except Exception as e:
            await session.rollback()
            logger.error("guidance.save_report.db_failed", error=str(e))

    return {}


async def save_memory_node(state: GuidanceState) -> dict:
    """按需压缩摘要并 UPSERT 到 guidance_sessions。"""
    messages = state.get("messages", [])
    user_id = state["user_id"]
    session_id = state["session_id"]
    tenant_id = state["tenant_id"]
    thread_id = build_thread_id(user_id, session_id)
    summary = state.get("existing_summary")

    if state.get("should_summarize", False):
        try:
            summary = await compress_to_summary(messages, summary)
        except Exception as e:
            logger.warning("guidance.save_memory.compress_failed", error=str(e))

    async with AsyncSessionLocal() as session:
        try:
            await session.execute(
                text("""
                    INSERT INTO guidance_sessions
                        (id, tenant_id, claimant_id, session_id, thread_id,
                         claim_type, case_id, claim_review_id, summary, status)
                    VALUES
                        (:id, :tenant_id, :claimant_id, :session_id, :thread_id,
                         :claim_type, :case_id, :claim_review_id, :summary, 'in_progress')
                    ON CONFLICT (thread_id) DO UPDATE
                        SET summary = EXCLUDED.summary,
                            updated_at = NOW()
                """),
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "claimant_id": user_id,
                    "session_id": session_id,
                    "thread_id": thread_id,
                    "claim_type": state.get("claim_type", "general"),
                    "case_id": state.get("case_id") or None,
                    "claim_review_id": state.get("claim_review_id") or None,
                    "summary": summary,
                },
            )
            await session.commit()
        except Exception as e:
            await session.rollback()
            logger.warning("guidance.save_memory.db_failed", error=str(e))

    return {}
