# backend/agents/adjudication/state.py

from typing import Annotated, Optional
from typing_extensions import TypedDict
from langgraph.graph.message import add_messages
from langchain_core.messages import BaseMessage
from pydantic import BaseModel, Field


class RuleCheckResult(BaseModel):
    """单条规则轨校验结果（零 LLM，硬约束）"""
    rule_key:      str
    rule_name:     str
    passed:        bool
    detail:        str
    impact_amount: float = 0.0   # 该规则对可赔付金额的影响（负数表示扣减）
    hard:          bool = True   # True = 一票否决/强制人工


class ClauseMatchResult(BaseModel):
    """单条条款匹配结果（LLM 结构化输出）"""
    clause_no:    str
    clause_title: str
    clause_type:  str            # coverage / exclusion / definition / condition
    applies:      bool           # 案情是否落入该条款情形（免责条款 applies=True 表示触发免责）
    score:        int            # 条款匹配可信度 0-100
    opinion:      str            # 判断说明
    evidence:     str            # 案情中的对应事实


class AmountBreakdown(BaseModel):
    """金额核算轨结果（确定性计算）"""
    claimed_amount:  float
    coverage_limit:  float
    deductible:      float
    liability_ratio: float       # 责任比例 0-1
    payable_amount:  float
    ai_amount:       float       # 初审建议金额
    difference:      float       # 规则核算金额 - 初审建议金额
    reason:          str


class RiskFlag(BaseModel):
    """单个风险标记"""
    tag:         str            # 风险标签，如 "责任免除"、"金额超限"、"单证矛盾"
    severity:    str            # high / medium / low
    description: str
    evidence:    str
    action:      str            # 建议动作：补件/核实/调查/转人工


class RiskFlagReport(BaseModel):
    """风险分析报告（LLM 结构化输出）"""
    risk_flags:      list[RiskFlag]
    overall_summary: str         # 整体说明，不超过80字


class AdjusterDecision(BaseModel):
    """核赔员确认决策（interrupt 恢复时传入）"""
    action:          str            # "approve" / "modify"
    decision:        str            # pay / partial_pay / reject / supplement / investigate
    approved_amount: float = 0.0
    modifications:   list[dict] = Field(default_factory=list)
    adjuster_id:     str = ""
    comment:         str = ""


class AdjudicationState(TypedDict):
    """核赔决策 Agent 完整 State"""

    messages:         Annotated[list[BaseMessage], add_messages]
    claimant_id:      str
    adjuster_id:      str         # 发起核赔的核赔员（可为空，由确认环节补）
    tenant_id:        str
    adjudication_id:  str         # claim_adjudications 表 ID
    case_id:          str         # claim_cases 表 ID
    review_id:        str         # claim_reviews 表 ID（初审报告）
    policy_id:        str         # policies 表 ID

    case_profile:     dict        # 案件画像（claim_reviews.structured_data）
    review_summary:   dict        # 初审意见（claim_reviews.summary）
    policy_context:   dict        # 保单规则 + 条款列表

    rule_results:     list[dict]
    clause_results:   list[dict]
    amount_result:    Optional[dict]

    pre_review_summary: dict

    risk_flags:      list[dict]
    risk_summary:    str

    adjuster_notified: bool
    adjuster_decision: Optional[dict]

    final_result:     Optional[dict]
    published:        bool

    fallback_used:     bool
    structured_output: Optional[dict]
