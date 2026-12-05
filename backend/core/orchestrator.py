# backend/core/orchestrator.py
# Orchestrator：Agent 编排服务
# 职责：接收 API 层请求 → 单 Agent 直达 / 多 Agent 串联 Pipeline

from __future__ import annotations

import uuid
from enum import Enum
from typing import Any, Optional

from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from backend.core.exceptions import PipelineError
from backend.core.logger import get_logger
from backend.core.retry import with_retry

logger = get_logger(__name__)


class ExecutionMode(str, Enum):
    """执行模式：决定一个请求怎么跑"""
    SINGLE   = "single"     # 单 Agent 直达（最常见）
    PIPELINE = "pipeline"   # 多 Agent 串联（案件初审 → 核赔预审）
    CLARIFY  = "clarify"    # 澄清对话（意图不明，需追问）


class AgentType(str, Enum):
    """四个 Agent 的类型标识"""
    QA           = "qa"            # 条款知识问答
    CLAIM_REVIEW = "claim_review"  # 案件智能审核
    ADJUDICATION = "adjudication"  # 核赔决策
    GUIDANCE     = "guidance"      # 智能理赔引导


class AgentRequest(BaseModel):
    """所有 Agent 请求的统一入参 Schema"""
    user_id:      str = Field(..., description="发起请求的用户 ID")
    tenant_id:    str = Field(default="tenant_default", description="租户 ID")
    session_id:   str = Field(..., description="会话 ID，用于 thread_id 拼接")
    agent_type:   AgentType = Field(..., description="目标 Agent 类型")
    user_message: str = Field(..., description="用户输入的原始文本")
    context:      dict[str, Any] = Field(default_factory=dict,
                                         description="附加上下文（文件路径/案件 ID 等）")
    pipeline_mode: bool = Field(default=False, description="是否强制走串联 Pipeline")

    @property
    def thread_id(self) -> str:
        """LangGraph Checkpointer 使用的线程 ID（与各 Agent 的 build_thread_id 格式一致）"""
        return f"user_{self.user_id}_session_{self.session_id}"


class AgentResponse(BaseModel):
    """所有 Agent 响应的统一出参 Schema"""
    success:       bool = Field(..., description="执行是否成功")
    agent_type:    AgentType = Field(..., description="实际执行的 Agent 类型")
    content:       str = Field(default="", description="主要文本响应内容")
    structured:    Optional[dict[str, Any]] = Field(default=None,
                                                     description="结构化数据（评分/报告等）")
    fallback_used: bool = Field(default=False, description="是否触发了降级处理")
    error_msg:     Optional[str] = Field(default=None, description="失败时的错误信息")
    metadata:      dict[str, Any] = Field(default_factory=dict, description="附加元数据")


class PipelineResult(BaseModel):
    """多 Agent 串联 Pipeline 的聚合结果"""
    steps:    list[AgentResponse] = Field(default_factory=list)
    combined: dict[str, Any] = Field(default_factory=dict)


class Orchestrator:
    """
    Agent 编排服务。

    职责：
        - 单 Agent 模式：直接调用对应 Agent 的 LangGraph 图
        - 串联 Pipeline 模式：按顺序调用多个 Agent，前序输出注入后序输入
        - 澄清对话模式：API 层直接返回结构化追问，不在此类中执行
    """

    def __init__(self):
        self._agent_graphs: dict[AgentType, Any] = {}

        # 案件初审 → 核赔预审：核赔图会在 Human-in-the-Loop 节点暂停，
        # 由核赔员在前端确认后再 resume，Pipeline 不会替人做决定。
        self._pipelines: dict[str, list[AgentType]] = {
            "claim_process": [AgentType.CLAIM_REVIEW, AgentType.ADJUDICATION],
        }

        logger.info("orchestrator.initialized")

    def _get_agent_graph(self, agent_type: AgentType) -> Any:
        """懒加载 Agent 的 LangGraph 编译图。"""
        if agent_type not in self._agent_graphs:
            if agent_type == AgentType.QA:
                from backend.agents.qa.graph import build_qa_graph
                self._agent_graphs[agent_type] = build_qa_graph()

            elif agent_type == AgentType.CLAIM_REVIEW:
                from backend.agents.claim_review.graph import build_claim_review_graph
                self._agent_graphs[agent_type] = build_claim_review_graph()

            elif agent_type == AgentType.ADJUDICATION:
                from backend.agents.adjudication.graph import build_adjudication_graph
                self._agent_graphs[agent_type] = build_adjudication_graph()

            elif agent_type == AgentType.GUIDANCE:
                from backend.agents.guidance.graph import build_guidance_graph
                self._agent_graphs[agent_type] = build_guidance_graph()

            else:
                raise ValueError(f"未知 AgentType: {agent_type}")

            logger.info("orchestrator.agent_graph_loaded", agent_type=agent_type.value)

        return self._agent_graphs[agent_type]

    async def handle(self, request: AgentRequest) -> AgentResponse:
        """统一请求处理入口，所有异常都转成失败响应。"""
        logger.info(
            "orchestrator.handle_start",
            agent_type=request.agent_type.value,
            user_id=request.user_id,
            pipeline_mode=request.pipeline_mode,
        )

        try:
            if request.pipeline_mode:
                result = await self._run_pipeline(request)
                return self._aggregate_pipeline(result, request)
            return await self._run_single_agent(request)

        except Exception as e:
            logger.error(
                "orchestrator.handle_failed",
                agent_type=request.agent_type.value,
                error=str(e),
                exc_info=True,
            )
            return AgentResponse(
                success=False,
                agent_type=request.agent_type,
                content="系统处理请求时遇到问题，请稍后再试。",
                error_msg=str(e),
            )

    async def _run_single_agent(self, request: AgentRequest) -> AgentResponse:
        """单 Agent 直达模式：直接调用目标 Agent 的 LangGraph 图。"""
        graph = self._get_agent_graph(request.agent_type)

        initial_state = {
            "messages": [HumanMessage(content=request.user_message)],
            "user_id": request.user_id,
            "tenant_id": request.tenant_id,
            "session_id": request.session_id,
            # 兼容各 Agent 的字段命名
            "claimant_id": request.context.get("claimant_id", request.user_id),
            "adjuster_id": request.context.get("adjuster_id", ""),
            **request.context,
        }

        config = {"configurable": {"thread_id": request.context.get("thread_id") or request.thread_id}}

        @with_retry(agent_type=request.agent_type.value)
        async def _invoke():
            return await graph.ainvoke(initial_state, config=config)

        result_state = await _invoke()

        # 核赔图在 interrupt 处暂停时没有新增 AI 消息，单独给出提示
        interrupts = result_state.get("__interrupt__") if isinstance(result_state, dict) else None
        if interrupts:
            content = "AI 预审已完成，等待核赔员确认。"
            structured = result_state.get("pre_review_summary")
        else:
            messages = result_state.get("messages", []) if isinstance(result_state, dict) else []
            last_message = messages[-1] if messages else None
            content = last_message.text if hasattr(last_message, "text") else ""
            structured = result_state.get("structured_output") if isinstance(result_state, dict) else None

        metadata = {"interrupted": bool(interrupts)}
        if request.context.get("adjudication_id"):
            metadata["adjudication_id"] = request.context["adjudication_id"]

        return AgentResponse(
            success=True,
            agent_type=request.agent_type,
            content=content,
            structured=structured,
            fallback_used=bool(result_state.get("fallback_used", False))
            if isinstance(result_state, dict) else False,
            metadata=metadata,
        )

    async def _ensure_adjudication_row(self, context: dict) -> dict:
        """
        为 Pipeline 准备核赔单：同一份初审报告只建一张单。
        返回可注入 adjudication 图 State 的上下文；缺关键 ID 时返回空 dict。
        """
        review_id = context.get("review_id")
        case_id = context.get("case_id")
        tenant_id = context.get("tenant_id", "tenant_default")
        if not review_id or not case_id:
            return {}

        from sqlalchemy import text

        from backend.dependencies import AsyncSessionLocal

        async with AsyncSessionLocal() as session:
            row = (await session.execute(
                text("""
                    SELECT id FROM claim_adjudications
                    WHERE review_id = :review_id AND tenant_id = :tenant_id
                """),
                {"review_id": review_id, "tenant_id": tenant_id},
            )).mappings().fetchone()
            if row:
                return {"adjudication_id": str(row["id"])}

            adjudication_id = str(uuid.uuid4())
            await session.execute(
                text("""
                    INSERT INTO claim_adjudications
                        (id, tenant_id, case_id, review_id, adjuster_id, status)
                    VALUES
                        (:id, :tenant_id, :case_id, :review_id, NULL, 'processing')
                """),
                {
                    "id": adjudication_id, "tenant_id": tenant_id,
                    "case_id": case_id, "review_id": review_id,
                },
            )
            await session.execute(
                text("""
                    UPDATE claim_cases
                    SET status = 'pending_decision', updated_at = NOW()
                    WHERE id = :case_id AND status = 'reviewing'
                """),
                {"case_id": case_id},
            )
            await session.commit()
        return {"adjudication_id": adjudication_id}

    async def _run_pipeline(self, request: AgentRequest) -> PipelineResult:
        """多 Agent 串联 Pipeline：前序 structured_output 注入后序 context。"""
        pipeline_key = request.context.get("pipeline_key", "claim_process")
        if pipeline_key not in self._pipelines:
            raise PipelineError(f"未知 Pipeline 类型: {pipeline_key}")

        agent_sequence = self._pipelines[pipeline_key]
        result = PipelineResult()
        current_context = dict(request.context)
        current_context.setdefault("tenant_id", request.tenant_id)
        current_context.setdefault("claimant_id", request.user_id)

        for idx, agent_type in enumerate(agent_sequence):
            # 核赔步骤需要先落一条 claim_adjudications 记录
            if agent_type == AgentType.ADJUDICATION:
                prepared = await self._ensure_adjudication_row(current_context)
                if not prepared:
                    logger.warning("orchestrator.pipeline_missing_adjudication_context")
                    break
                current_context.update(prepared)
                # 核赔的 interrupt/resume 必须与 confirm 接口使用同一个 thread_id
                current_context["thread_id"] = f"adjudication_{prepared['adjudication_id']}"

            step_request = AgentRequest(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                session_id=f"{request.session_id}_step{idx}",
                agent_type=agent_type,
                user_message=request.user_message,
                context=current_context,
                pipeline_mode=False,
            )

            logger.info(
                "orchestrator.pipeline_step_start",
                step=idx + 1, total=len(agent_sequence), agent_type=agent_type.value,
            )

            step_response = await self._run_single_agent(step_request)
            result.steps.append(step_response)

            if not step_response.success or step_response.fallback_used:
                logger.warning(
                    "orchestrator.pipeline_step_failed",
                    step=idx + 1, agent_type=agent_type.value,
                    error=step_response.error_msg,
                    fallback_used=step_response.fallback_used,
                )
                break

            if step_response.structured:
                current_context[f"{agent_type.value}_result"] = step_response.structured

            if agent_type == AgentType.CLAIM_REVIEW and step_response.structured:
                review_id = step_response.structured.get("review_id")
                case_id = step_response.structured.get("case_id")
                if not review_id or not case_id:
                    logger.warning("orchestrator.pipeline_missing_review_ids")
                    break
                current_context["review_id"] = review_id
                current_context["case_id"] = case_id
                current_context["claimant_id"] = step_response.structured.get(
                    "claimant_id", request.user_id)

        return result

    def _aggregate_pipeline(self, pipeline_result: PipelineResult,
                            request: AgentRequest) -> AgentResponse:
        """聚合 Pipeline 各步骤结果。"""
        combined = {}
        all_contents = []
        any_success = False

        for idx, step in enumerate(pipeline_result.steps):
            combined[f"step_{idx + 1}"] = {
                "agent_type": step.agent_type.value,
                "success": step.success,
                "structured": step.structured,
                "metadata": step.metadata,
            }
            if step.success:
                any_success = True
                if step.content:
                    all_contents.append(step.content)

        return AgentResponse(
            success=any_success,
            agent_type=request.agent_type,
            content="\n\n---\n\n".join(all_contents),
            structured=combined,
            fallback_used=any(s.fallback_used for s in pipeline_result.steps),
        )


_orchestrator_instance: Optional[Orchestrator] = None


def get_orchestrator() -> Orchestrator:
    """获取 Orchestrator 单例（FastAPI 依赖注入使用）"""
    global _orchestrator_instance
    if _orchestrator_instance is None:
        _orchestrator_instance = Orchestrator()
    return _orchestrator_instance


if __name__ == "__main__":
    import asyncio

    from backend.core.logger import configure_logging

    configure_logging()

    async def main():
        # 单 Agent 示例：条款问答
        orc = Orchestrator()
        request = AgentRequest(
            user_id="<user_id>",
            session_id="demo-qa",
            agent_type=AgentType.QA,
            user_message="车险的免赔额一般怎么计算？",
        )
        result = await orc.handle(request)
        print(result)

    asyncio.run(main())
