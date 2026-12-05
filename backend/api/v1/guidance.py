# backend/api/v1/guidance.py

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field
from sqlalchemy import text
from sse_starlette.sse import EventSourceResponse

from backend.agents.guidance.graph import guidance_graph
from backend.agents.guidance.prompts import CLAIM_TYPE_LABELS
from backend.agents.guidance.state import GuidanceStage
from backend.core.logger import get_logger
from backend.core.memory import build_config, build_thread_id
from backend.dependencies import AsyncSessionLocal, get_current_user

router = APIRouter()
logger = get_logger(__name__)
_graph = guidance_graph

_CLAIM_TYPES = {"auto", "accident", "property", "general"}


class StartSessionRequest(BaseModel):
    claim_type: str = Field("general", description="auto/accident/property/general")
    policy_no: str | None = Field(None, description="保单号（可选）")
    case_id: str | None = Field(None, description="关联案件 ID（可选）")
    claim_review_id: str | None = Field(None, description="关联初审报告 ID（可选）")


class ChatRequest(BaseModel):
    message: str


@router.post("/sessions", status_code=201)
async def start_session(
    req: StartSessionRequest,
    current_user: dict = Depends(get_current_user),
):
    """创建理赔引导会话，同步返回首轮开场白。"""
    claim_type = req.claim_type or "general"
    if claim_type not in _CLAIM_TYPES:
        raise HTTPException(status_code=400,
                            detail="险种仅支持 auto / accident / property / general")

    user_id = current_user["user_id"]
    tenant_id = current_user["tenant_id"]
    session_id = str(uuid.uuid4())
    thread_id = build_thread_id(user_id, session_id)

    case_id = req.case_id
    claim_review_id = req.claim_review_id
    policy_no = req.policy_no

    if case_id:
        async with AsyncSessionLocal() as session:
            row = (await session.execute(
                text("""
                    SELECT claimant_id, claim_type, policy_no
                    FROM claim_cases
                    WHERE id = :case_id AND tenant_id = :tenant_id
                """),
                {"case_id": case_id, "tenant_id": tenant_id},
            )).mappings().fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="案件不存在")
            if row["claimant_id"] != user_id:
                raise HTTPException(status_code=403, detail="无权为该案件发起引导")
            claim_type = row["claim_type"] or claim_type
            policy_no = policy_no or row["policy_no"]

    async with AsyncSessionLocal() as session:
        await session.execute(
            text("""
                INSERT INTO guidance_sessions
                    (id, tenant_id, claimant_id, session_id, thread_id,
                     claim_type, case_id, claim_review_id, status)
                VALUES
                    (:id, :tenant_id, :claimant_id, :session_id, :thread_id,
                     :claim_type, :case_id, :claim_review_id, 'in_progress')
            """),
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tenant_id,
                "claimant_id": user_id,
                "session_id": session_id,
                "thread_id": thread_id,
                "claim_type": claim_type,
                "case_id": case_id,
                "claim_review_id": claim_review_id,
            },
        )
        await session.commit()

    initial_state = {
        "messages": [HumanMessage(content="[开始理赔引导]")],
        "user_id": user_id,
        "tenant_id": tenant_id,
        "session_id": session_id,
        "claim_type": claim_type,
        "policy_id": None,
        "policy_no": policy_no or "",
        "case_id": case_id,
        "claim_review_id": claim_review_id,
        "case_profile": {},
        "current_stage": GuidanceStage.INTAKE.value,
        "stage_turn_count": 0,
        "total_turn_count": 0,
        "max_turns": 30,
        "collected_facts": {},
        "checklist": [],
        "provided_documents": [],
        "missing_documents": [],
        "missing_info": [],
        "followup_count": 0,
        "last_answer_quality": "basic",
        "existing_summary": None,
        "should_summarize": False,
        "report": None,
        "fallback_used": False,
        "structured_output": None,
    }

    config = build_config(user_id, session_id)
    result = await _graph.ainvoke(initial_state, config=config)
    opening_msg = _get_last_ai_message(result.get("messages", []))

    logger.info("guidance.session_started", session_id=session_id,
                claim_type=claim_type, case_id=case_id)

    return {
        "session_id": session_id,
        "claim_type": claim_type,
        "claim_type_label": CLAIM_TYPE_LABELS.get(claim_type, "财产险"),
        "status": "in_progress",
        "message": opening_msg,
    }


@router.post("/sessions/{session_id}/chat")
async def chat(
    session_id: str,
    req: ChatRequest,
    current_user: dict = Depends(get_current_user),
):
    """报案人发送消息，引导专员生成回应（MemorySaver 自动恢复历史）。"""
    user_id = current_user["user_id"]
    tenant_id = current_user["tenant_id"]

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                SELECT session_id FROM guidance_sessions
                WHERE session_id = :session_id
                  AND tenant_id = :tenant_id
                  AND claimant_id = :user_id
            """),
            {"session_id": session_id, "tenant_id": tenant_id, "user_id": user_id},
        )
        if not result.fetchone():
            raise HTTPException(status_code=404, detail="理赔引导会话不存在")

    config = build_config(user_id, session_id)
    state_update = {
        "messages": [HumanMessage(content=req.message)],
        "user_id": user_id,
        "session_id": session_id,
        "tenant_id": tenant_id,
    }

    result = await _graph.ainvoke(state_update, config=config)

    current_stage = result.get("current_stage", GuidanceStage.INTAKE.value)
    total_turns = result.get("total_turn_count", 0)
    is_finished = current_stage == GuidanceStage.FINISHED.value
    reply = _get_last_ai_message(result.get("messages", []))

    response = {
        "session_id": session_id,
        "reply": reply,
        "current_stage": current_stage,
        "total_turns": total_turns,
        "is_finished": is_finished,
        "missing_documents": result.get("missing_documents", []),
    }

    if is_finished:
        report = result.get("report") or {}
        response["report_summary"] = {
            "overall_score": report.get("overall_score", 0),
            "missing_documents": report.get("missing_documents", []),
            "next_step_advice": report.get("next_step_advice", ""),
        }

    return response


@router.get("/sessions/{session_id}/report")
async def get_report(
    session_id: str,
    current_user: dict = Depends(get_current_user),
):
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            text("""
                SELECT session_id, claim_type, status, overall_score, report, finished_at
                FROM guidance_sessions
                WHERE session_id = :session_id
                  AND claimant_id = :user_id
            """),
            {"session_id": session_id, "user_id": current_user["user_id"]},
        )).mappings().fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="理赔引导记录不存在")
    if row["status"] != "finished":
        raise HTTPException(status_code=400, detail="引导尚未结束，报告生成中")

    report = row["report"] if isinstance(row["report"], dict) else (
        json.loads(row["report"]) if row["report"] else {}
    )

    return {
        "session_id": row["session_id"],
        "claim_type": row["claim_type"],
        "claim_type_label": CLAIM_TYPE_LABELS.get(row["claim_type"], "财产险"),
        "overall_score": row["overall_score"],
        "claim_summary": report.get("claim_summary", ""),
        "dimensions": report.get("dimensions", []),
        "documents": report.get("documents", []),
        "missing_documents": report.get("missing_documents", []),
        "timeline": report.get("timeline", []),
        "risk_notes": report.get("risk_notes", []),
        "strengths": report.get("strengths", []),
        "improvements": report.get("improvements", []),
        "overall_comment": report.get("overall_comment", ""),
        "recommended_topics": report.get("recommended_topics", []),
        "next_step_advice": report.get("next_step_advice", ""),
    }


@router.get("/sessions")
async def list_sessions(current_user: dict = Depends(get_current_user)):
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            text("""
                SELECT session_id, claim_type, overall_score,
                       status, finished_at, created_at
                FROM guidance_sessions
                WHERE claimant_id = :user_id
                ORDER BY created_at DESC
                LIMIT 50
            """),
            {"user_id": current_user["user_id"]},
        )).mappings().all()

    return {
        "items": [
            {
                "session_id": row["session_id"],
                "claim_type": row["claim_type"],
                "claim_type_label": CLAIM_TYPE_LABELS.get(row["claim_type"], "财产险"),
                "overall_score": row["overall_score"],
                "status": row["status"],
                "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            }
            for row in rows
        ],
        "total": len(rows),
    }


@router.post("/sessions/{session_id}/chat/stream")
async def chat_stream(
    session_id: str,
    req: ChatRequest,
    current_user: dict = Depends(get_current_user),
):
    """SSE 流式接口：逐 token 推送引导专员回复。"""
    user_id = current_user["user_id"]
    tenant_id = current_user["tenant_id"]

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            text("""
                SELECT session_id FROM guidance_sessions
                WHERE session_id = :sid AND tenant_id = :tid AND claimant_id = :uid
            """),
            {"sid": session_id, "tid": tenant_id, "uid": user_id},
        )
        if not result.fetchone():
            raise HTTPException(status_code=404, detail="理赔引导会话不存在")

    config = build_config(user_id, session_id)
    state_update = {
        "messages": [HumanMessage(content=req.message)],
        "user_id": user_id,
        "session_id": session_id,
        "tenant_id": tenant_id,
    }

    async def event_generator():
        try:
            async for event in _graph.astream_events(state_update, config=config, version="v2"):
                evt = event["event"]
                node = event.get("metadata", {}).get("langgraph_node", "")
                if evt == "on_chat_model_stream" and node == "generate_response":
                    chunk = event["data"].get("chunk")
                    if chunk and chunk.content:
                        yield {
                            "data": json.dumps(
                                {"type": "token", "content": chunk.content},
                                ensure_ascii=False,
                            )
                        }

            final = await _graph.aget_state(config)
            state = final.values if final else {}
            current_stage = state.get("current_stage", GuidanceStage.INTAKE.value)
            total_turns = state.get("total_turn_count", 0)
            is_finished = current_stage == GuidanceStage.FINISHED.value
            reply = _get_last_ai_message(state.get("messages", []))

            done_payload = {
                "type": "done",
                "reply": reply,
                "current_stage": current_stage,
                "total_turns": total_turns,
                "is_finished": is_finished,
                "missing_documents": state.get("missing_documents", []),
            }
            if is_finished:
                report = state.get("report") or {}
                done_payload["report_summary"] = {
                    "overall_score": report.get("overall_score", 0),
                    "missing_documents": report.get("missing_documents", []),
                    "next_step_advice": report.get("next_step_advice", ""),
                }

            yield {"data": json.dumps(done_payload, ensure_ascii=False)}

        except Exception as e:
            logger.error("guidance.chat_stream_error", error=str(e), exc_info=True)
            yield {
                "data": json.dumps(
                    {"type": "error", "message": "流式输出异常，请重试"},
                    ensure_ascii=False,
                )
            }

    return EventSourceResponse(event_generator())


def _get_last_ai_message(messages: list) -> str:
    for msg in reversed(messages):
        if isinstance(msg, AIMessage):
            content = msg.content
            if isinstance(content, list):
                return "".join(
                    p.get("text", "") if isinstance(p, dict) else str(p)
                    for p in content
                )
            return str(content)
    return "理赔引导已开始，请稍候..."
