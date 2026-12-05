# backend/api/v1/unified_chat.py
# 统一 AI 助手入口：意图识别 → 路由决策可视化 → Agent 执行
#
# SSE 事件类型：
#   routing_decision  路由决策结果（agent_type / confidence / reason / execution_mode）
#   progress          QA 流水线进度提示（检索条款库...等）
#   token             QA Agent 流式 token
#   guidance          非 QA 意图的引导消息（含跳转链接）
#   pipeline_plan     多 Agent 协同计划（steps 数组，含各步 label/desc/action_url）
#   meta              QA 回答完毕后的元数据（answer_mode / sources 等）
#   done              流结束信号
#   error             异常

import json
import re
from dataclasses import dataclass

from fastapi import APIRouter, Depends
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from backend.core.llm_factory import get_llm
from backend.core.logger import get_logger
from backend.core.memory import build_thread_id
from backend.core.orchestrator import AgentType, ExecutionMode
from backend.dependencies import get_current_user

router = APIRouter()
logger = get_logger(__name__)


_AGENT_DISPLAY = {
    AgentType.QA:           "条款知识问答",
    AgentType.CLAIM_REVIEW: "案件智能审核",
    AgentType.ADJUDICATION: "核赔决策",
    AgentType.GUIDANCE:     "理赔引导",
}

_GUIDANCE = {
    AgentType.CLAIM_REVIEW: {
        "message": "检测到您需要审核理赔材料。请前往「案件审核」页面登记案件并上传 PDF 材料，"
                   "AI 将从材料完整性、条款适用性、责任认定、金额、一致性、时效六个维度初审。",
        "action_label": "前往案件审核",
        "action_url": "/claims",
    },
    AgentType.ADJUDICATION: {
        "message": "检测到您需要处理核赔。请前往「核赔工作台」查看 AI 预审结论与风险标记，"
                   "核赔员确认或修改后发布决定。",
        "action_label": "前往核赔工作台",
        "action_url": "/adjudications",
    },
    AgentType.GUIDANCE: {
        "message": "检测到您需要理赔流程引导。请前往「理赔引导」页面选择险种，"
                   "AI 会协助梳理案情、核对单证并说明后续流程。",
        "action_label": "开始理赔引导",
        "action_url": "/guidance",
    },
}

# QA Agent 节点进度提示（需与 qa.py 保持一致）
_PROGRESS_LABELS = {
    "classify_query":        "理解问题中...",
    "load_memory_and_embed": "检索条款库...",
    "retrieve":              "召回相关条款...",
    "rerank":                "精排中...",
    "hyde_generate":         "理解问题中...",
    "multi_query_rewrite":   "改写查询中...",
    "generate_general":      "思考中...",
}
_GENERATE_NODES = {"generate_rag", "generate_direct", "generate_general"}


_STRIP_TAIL_RE = re.compile(r"[\s!！?？。~～,.，。]+$")

_HELLO_KEYWORDS = frozenset([
    "你好", "您好", "hi", "hello", "hey", "哈喽", "嗨",
    "在吗", "在不在", "在线吗", "有人吗",
])

_THANKS_KEYWORDS = frozenset([
    "谢谢", "感谢", "多谢", "谢了", "非常感谢", "万分感谢",
    "辛苦了", "辛苦", "麻烦了", "不好意思",
    "好的好的", "明白了", "懂了", "知道了", "收到",
])

_BYE_KEYWORDS = frozenset([
    "再见", "拜拜", "拜", "88", "886", "bye", "goodbye", "byebye",
    "下次见", "下次再聊", "先走了", "先撤了", "溜了", "闪了",
])

_IDENTITY_RE = re.compile(
    r"(你|您)(是谁|叫什么|的名字|是什么|是.*AI|是.*机器人|是.*助手)"
    r"|介绍.{0,4}(你自己|自己|一下)"
    r"|你是谁"
    r"|你叫(啥|什么名)",
    re.IGNORECASE,
)

_CAPABILITY_RE = re.compile(
    r"(你|您)(能|可以|会).{0,6}(做|帮|干)"
    r"|(你|您).{0,4}(功能|用途|能力|特点)"
    r"|怎么(用|使用)(你|您|这个)?"
    r"|(使用说明|帮助菜单|help|usage)"
    r"|你能帮(我|忙)吗",
    re.IGNORECASE,
)


_MULTI_AGENT_TIP = (
    "- **多 Agent 协同**：描述「帮我走完理赔流程」，"
    "AI 将串联案件初审 + 核赔预审，核赔决定仍由核赔员签字确认\n"
)

_REPLY_HELLO = (
    "您好！我是 **ClaimGuide 保险理赔 AI 助手**。\n\n"
    "我可以帮您：\n"
    "- **条款问答**：直接提问，我会检索保单条款并给出依据\n"
    "- **案件审核**：上传案件 PDF，AI 从六个维度完成初审\n"
    "- **核赔决策**：核赔员查看 AI 预审与风险标记，确认后发布决定\n"
    "- **理赔引导**：按险种梳理案情、核对单证、说明后续流程\n"
    + _MULTI_AGENT_TIP
    + "\n请问有什么可以帮到您？"
)

_REPLY_THANKS = (
    "不客气，很高兴能帮到您！\n\n"
    "如果还有其他理赔问题，随时告诉我。"
)

_REPLY_BYE = (
    "再见！祝您理赔办理顺利。\n\n"
    "如有新的问题，欢迎随时回来咨询。"
)

_REPLY_IDENTITY = (
    "我是 **ClaimGuide 保险理赔 AI 助手**，一个面向财产险理赔的智能作业平台。\n\n"
    "我由多个专业 Agent 协同构成：\n"
    "- **条款知识问答 Agent**：混合检索保单条款，回答带条款号依据\n"
    "- **案件智能审核 Agent**：六维度并行初审案件材料\n"
    "- **核赔决策 Agent**：规则轨 + 条款匹配轨 + 金额核算轨，人工签字确认\n"
    "- **理赔引导 Agent**：按险种引导报案、备齐单证、说明流程时效\n"
    + _MULTI_AGENT_TIP
    + "\n有什么可以帮到您吗？"
)

_REPLY_CAPABILITY = (
    "我能为您提供以下功能：\n\n"
    "**单 Agent 直达**\n"
    "- 直接输入条款问题 → 条款知识问答（RAG 检索）\n"
    "- 「帮我审核案件材料」 → 上传 PDF，六维度智能初审\n"
    "- 「处理待核赔案件」 → 核赔工作台，AI 预审 + 人工确认\n"
    "- 「理赔需要哪些材料」 → 按险种进入理赔引导\n\n"
    "**多 Agent 协同**\n"
    + _MULTI_AGENT_TIP
    + "\n直接告诉我您的需求，我会自动路由到最合适的 Agent。"
)


def _pre_filter(text: str) -> str | None:
    """规则前置拦截五类社交/元场景（零 Token）。"""
    t = text.strip()
    t_lower = _STRIP_TAIL_RE.sub("", t.lower())

    if t_lower in _HELLO_KEYWORDS:
        return _REPLY_HELLO
    if t_lower in _THANKS_KEYWORDS:
        return _REPLY_THANKS
    if t_lower in _BYE_KEYWORDS:
        return _REPLY_BYE
    if _IDENTITY_RE.search(t):
        return _REPLY_IDENTITY
    if _CAPABILITY_RE.search(t):
        return _REPLY_CAPABILITY
    return None


_ROUTE_PROMPT = """判断用户需求应路由到哪个功能。

可选功能：
- qa           : 保险条款知识问答（询问保障范围、免责、免赔额、理赔条件等）
- claim_review : 案件材料智能审核（用户提到"审核材料""案件初审""帮我看看能不能赔"等，需上传 PDF）
- adjudication : 核赔决策（核赔员提到"核赔""待确认案件""赔付决定"等）
- guidance     : 理赔流程引导（用户问"怎么理赔""需要哪些材料""报案流程""多久到账"等）
- multi_agent  : 理赔全流程（用户要求一次走完"初审 + 核赔"或"全流程"）
- clarify      : 意图不明确，无法判断，需要追问

严格按以下 JSON 格式返回，不要有其他内容：
{{"label": "功能名", "reason": "一句话说明判断依据"}}

用户输入：{message}"""

_LABEL_TO_AGENT: dict[str, AgentType] = {
    "qa":           AgentType.QA,
    "claim_review": AgentType.CLAIM_REVIEW,
    "adjudication": AgentType.ADJUDICATION,
    "guidance":     AgentType.GUIDANCE,
    "multi_agent":  AgentType.CLAIM_REVIEW,   # pipeline 入口占位
    "clarify":      AgentType.QA,
}

_LABEL_TO_MODE: dict[str, ExecutionMode] = {
    "qa":           ExecutionMode.SINGLE,
    "claim_review": ExecutionMode.SINGLE,
    "adjudication": ExecutionMode.SINGLE,
    "guidance":     ExecutionMode.SINGLE,
    "multi_agent":  ExecutionMode.PIPELINE,
    "clarify":      ExecutionMode.CLARIFY,
}

_VALID_LABELS = frozenset(_LABEL_TO_AGENT.keys())


@dataclass
class _RouteResult:
    label:          str
    agent_type:     AgentType
    execution_mode: ExecutionMode
    confidence:     float
    reason:         str


async def _llm_route(message: str) -> _RouteResult:
    """LLM 跨 Agent 路由，异常时降级到条款问答。"""
    try:
        llm = get_llm("intent", temperature=0)
        resp = await llm.ainvoke([HumanMessage(content=_ROUTE_PROMPT.format(message=message))])
        raw = resp.text.strip()
        parsed = json.loads(raw)
        label = parsed.get("label", "qa").strip().lower()
        reason = parsed.get("reason", "LLM 路由判断")

        if label not in _VALID_LABELS:
            logger.warning("unified_chat.llm_route_unknown_label", label=label, fallback="qa")
            label = "qa"

        logger.info("unified_chat.llm_route_result", label=label, reason=reason)

    except Exception as e:
        logger.warning("unified_chat.llm_route_failed", error=str(e), fallback="qa")
        label = "qa"
        reason = "路由判断异常，默认转入条款问答"

    return _RouteResult(
        label=label,
        agent_type=_LABEL_TO_AGENT[label],
        execution_mode=_LABEL_TO_MODE[label],
        confidence=0.85,
        reason=reason,
    )


class UnifiedChatRequest(BaseModel):
    session_id: str = Field(..., description="会话 ID")
    message:    str = Field(..., min_length=1, max_length=2000, description="用户输入")


def _sse(data: dict) -> dict:
    return {"data": json.dumps(data, ensure_ascii=False)}


@router.post("/stream")
async def unified_chat_stream(
    req: UnifiedChatRequest,
    current_user: dict = Depends(get_current_user),
):
    """统一 AI 助手流式接口（SSE）。"""

    async def event_generator():
        pre_reply = _pre_filter(req.message)
        if pre_reply is not None:
            yield _sse({"type": "token", "content": pre_reply})
            yield _sse({"type": "done"})
            return

        decision = await _llm_route(req.message)

        yield _sse({
            "type":           "routing_decision",
            "agent_type":     decision.agent_type.value,
            "agent_display":  _AGENT_DISPLAY.get(decision.agent_type, ""),
            "confidence":     round(decision.confidence, 4),
            "reason":         decision.reason,
            "execution_mode": decision.execution_mode.value,
        })

        label = decision.label

        if label == "qa":
            async for event in _stream_qa_agent(req, current_user):
                yield event

        elif label in ("claim_review", "adjudication", "guidance"):
            guidance = _GUIDANCE.get(decision.agent_type, {})
            yield _sse({
                "type":         "guidance",
                "message":      guidance.get("message", "请前往对应功能页面操作"),
                "action_label": guidance.get("action_label", ""),
                "action_url":   guidance.get("action_url", "/dashboard"),
            })

        elif label == "multi_agent":
            yield _sse({
                "type":     "pipeline_plan",
                "title":    "理赔全流程",
                "intro":    "已为您规划「理赔全流程」，建议按顺序完成以下两个步骤。"
                            "核赔环节由核赔员签字确认，AI 不直接作出赔付决定。",
                "steps": [
                    {
                        "step":         1,
                        "agent_type":   "claim_review",
                        "label":        "案件智能审核",
                        "desc":         "登记案件并上传 PDF 材料，AI 从六个维度完成初审并给出风险清单",
                        "action_label": "开始案件审核",
                        "action_url":   "/claims",
                        "tip":          "初审报告是核赔预审的输入，请先完成",
                    },
                    {
                        "step":         2,
                        "agent_type":   "adjudication",
                        "label":        "核赔决策",
                        "desc":         "AI 完成规则轨、条款匹配轨、金额核算轨预审，核赔员确认后发布决定",
                        "action_label": "前往核赔工作台",
                        "action_url":   "/adjudications",
                        "tip":          "需要核赔员及以上角色操作",
                    },
                ],
            })

        else:
            yield _sse({
                "type":    "guidance",
                "message": "您的问题我还不太确定应该用哪个功能来帮您，能否描述得更具体一些？"
                           "例如：您是想咨询条款、审核案件材料、了解理赔流程，还是查询核赔进度？",
                "action_label": "",
                "action_url":   "",
            })

        yield _sse({"type": "done"})

    return EventSourceResponse(event_generator())


async def _stream_qa_agent(req: UnifiedChatRequest, current_user: dict):
    """在统一入口中流式执行条款问答 Agent。"""
    from backend.core.orchestrator import get_orchestrator

    orchestrator = get_orchestrator()
    graph = orchestrator._get_agent_graph(AgentType.QA)

    thread_id = build_thread_id(current_user["user_id"], req.session_id)
    initial_state = {
        "messages":   [HumanMessage(content=req.message)],
        "user_id":    current_user["user_id"],
        "tenant_id":  current_user["tenant_id"],
        "session_id": req.session_id,
        "policy_id":  None,
        "query_type": "PRECISE",
    }
    config = {"configurable": {"thread_id": thread_id}}

    answer_mode = None
    confidence = 0.0
    sources: list[str] = []

    try:
        async for event in graph.astream_events(initial_state, config=config, version="v2"):
            evt = event["event"]
            node = event.get("metadata", {}).get("langgraph_node", "")

            if evt == "on_chain_start" and node in _PROGRESS_LABELS:
                yield _sse({"type": "progress", "stage": _PROGRESS_LABELS[node]})

            elif evt == "on_chat_model_stream" and node in _GENERATE_NODES:
                chunk = event["data"].get("chunk")
                if chunk and chunk.content:
                    yield _sse({"type": "token", "content": chunk.content})

            elif evt == "on_chain_end" and node in _GENERATE_NODES:
                output = event["data"].get("output", {})
                if output.get("answer_mode"):
                    answer_mode = output["answer_mode"]
                if output.get("sources"):
                    sources = output["sources"]
                confidence = (output.get("structured_output") or {}).get("confidence", confidence)

    except Exception as e:
        logger.error("unified_chat.qa_stream_error", error=str(e), exc_info=True)
        yield _sse({"type": "error", "message": "条款问答服务异常，请稍后重试"})
        return

    if answer_mode:
        yield _sse({"type": "meta", "answer_mode": answer_mode,
                    "confidence": confidence, "sources": sources})


if __name__ == '__main__':
    import asyncio

    async def main():
        result = await _llm_route("理赔需要准备哪些材料")
        print(result)

    asyncio.run(main())
