# backend/agents/guidance/state.py

from enum import Enum
from typing import Annotated, Optional

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field
from typing_extensions import TypedDict


class GuidanceStage(str, Enum):
    """理赔引导的五个阶段（状态机的状态取值）。"""
    INTAKE       = "intake"        # 受理：安抚 + 了解事故概况
    FACT_FINDING = "fact_finding"  # 事实采集：出险经过、损失、责任、就医
    DOCUMENTS    = "documents"     # 单证准备：按险种清单核对材料
    PROCESS      = "process"       # 流程指引：后续步骤、时效、注意事项
    FINISHED     = "finished"       # 终态：生成理赔引导报告


class AnswerQuality(str, Enum):
    """报案人单次回答的信息质量标签（驱动追问/换话题决策）。"""
    RICH      = "rich"        # 信息充分：时间/地点/经过/损失都有
    BASIC     = "basic"       # 基本可用：方向对但缺少关键细节
    VAGUE     = "vague"       # 较模糊：信息很少或答非所问
    NO_ANSWER = "no_answer"   # 未作答：明确不知道或为空


class ClaimFacts(BaseModel):
    """从对话中抽取的结构化案件事实（增量合并）。"""
    policy_no:           str = Field("", description="保单号")
    incident_date:       str = Field("", description="出险日期/时间")
    incident_location:   str = Field("", description="出险地点")
    incident_cause:      str = Field("", description="出险原因与经过")
    injury_description:  str = Field("", description="人员伤情/就医情况")
    loss_description:    str = Field("", description="财产损失情况")
    third_party:         Optional[bool] = Field(None, description="是否涉及第三方")
    police_reported:     Optional[bool] = Field(None, description="是否报警/报交警")
    emergency_treatment: Optional[bool] = Field(None, description="是否已就医/急救")
    notes:               str = Field("", description="其他补充信息")


class InteractionAssessment(BaseModel):
    """单轮回答评估：信息质量 + 新抽取事实 + 已提供单证。"""
    quality:            str = Field(description="rich/basic/vague/no_answer")
    facts:              ClaimFacts = Field(default_factory=ClaimFacts)
    provided_documents: list[str] = Field(default_factory=list,
                                          description="报案人本轮明确已提供的单证名称")
    missing_info:       list[str] = Field(default_factory=list,
                                          description="仍缺失的关键信息")


class DimensionEval(BaseModel):
    """单个维度的评估结果"""
    dimension:  str       = Field(description="评估维度名称")
    score:      int       = Field(description="得分 0-100")
    comment:    str       = Field(description="1-2句评语")
    highlights: list[str] = Field(default_factory=list, description="已就绪事项")
    weaknesses: list[str] = Field(default_factory=list, description="待补充事项")


class DocumentCheckItem(BaseModel):
    """单证核对项"""
    name:     str  = Field(description="单证名称")
    required: bool = Field(True, description="是否必备")
    status:   str  = Field("missing", description="provided/missing/optional")
    note:     str  = Field("", description="获取方式或替代说明")


class ProcessStep(BaseModel):
    """理赔流程步骤"""
    step:           str = Field(description="步骤名称")
    description:    str = Field(description="该步骤要做什么")
    estimated_days: str = Field("", description="预计时效，如 1-3 个工作日")


class GuidanceReport(BaseModel):
    """理赔引导报告"""
    claim_summary:      str = Field(description="基于对话整理的案情摘要")
    dimensions:         list[DimensionEval] = Field(default_factory=list,
                                                    description="材料准备度各维度评分")
    overall_score:      int = Field(description="综合准备度 0-100")
    documents:          list[DocumentCheckItem] = Field(default_factory=list,
                                                        description="单证核对清单")
    missing_documents:  list[str] = Field(default_factory=list, description="仍缺失的单证")
    timeline:           list[ProcessStep] = Field(default_factory=list, description="后续流程与时效")
    risk_notes:         list[str] = Field(default_factory=list, description="需要特别注意的风险点")
    strengths:          list[str] = Field(default_factory=list, description="已准备就绪的事项")
    improvements:       list[str] = Field(default_factory=list, description="建议尽快补充的事项")
    overall_comment:    str = Field(description="2-3句综合说明")
    recommended_topics: list[str] = Field(default_factory=list, description="后续需要关注的流程节点")
    next_step_advice:   str = Field(description="下一步行动建议（1-2句）")


class GuidanceState(TypedDict):
    """智能理赔引导 Agent 完整 State（跨轮由 MemorySaver 持久化）"""

    messages:         Annotated[list[BaseMessage], add_messages]
    user_id:          str            # 报案人 ID
    tenant_id:        str            # 租户 ID
    session_id:       str            # 会话 ID
    claim_type:       str            # auto / accident / property / general
    policy_id:        Optional[str]  # 关联保单
    policy_no:        str            # 保单号（口述或案件带入）
    case_id:          Optional[str]  # 关联案件
    claim_review_id:  Optional[str]  # 关联初审报告

    case_profile:     dict           # 案件画像（来自 claim_cases / claim_reviews）

    current_stage:    str            # GuidanceStage 枚举值
    stage_turn_count: int            # 当前阶段已进行轮数
    total_turn_count: int            # 总轮数
    max_turns:        int            # 轮数上限

    collected_facts:  dict           # ClaimFacts.model_dump() 增量合并结果
    checklist:        list[dict]     # 单证/事项清单（DB 或 LLM 生成）
    provided_documents: list[str]    # 已确认提供的单证
    missing_documents:  list[str]    # 仍缺失的必备单证
    missing_info:       list[str]    # 仍缺失的关键信息
    followup_count:     int          # 当前话题追问次数

    last_answer_quality: str         # AnswerQuality 枚举值

    existing_summary:  Optional[str]
    should_summarize:  bool

    report:            Optional[dict]

    fallback_used:     bool
    structured_output: Optional[dict]
