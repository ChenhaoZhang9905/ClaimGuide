from typing import Annotated, Optional
from typing_extensions import TypedDict
from langgraph.graph.message import add_messages      # 消息列表的「追加」合并器
from langchain_core.messages import BaseMessage
from pydantic import BaseModel, Field


# 一、案件结构化提取结果（LLM Function Calling 的输出目标）
class PolicyInfo(BaseModel):
    """案件关联的保单/产品信息。"""
    policy_no:       str   = Field(default="", description="保单号或条款编号")
    product_name:    str   = Field(default="", description="保险产品名称，如：机动车损失保险")
    insurance_type:  str   = Field(default="", description="险种：车险/意外险/家财险")
    insured_name:    str   = Field(default="", description="被保险人姓名")
    coverage_amount: float = Field(default=0.0, description="保险金额/责任限额（元）")
    deductible:      float = Field(default=0.0, description="免赔额（元）")
    effective_date:  str   = Field(default="", description="起保日期，如 2025-01-01")
    expiry_date:     str   = Field(default="", description="止保日期")


class ClaimDocument(BaseModel):
    """案件材料中的单份单证。"""
    doc_type:   str = Field(description="单证类型：报案记录/事故认定书/医疗票据/维修定损单/发票/身份证明/其他")
    doc_name:   str = Field(description="单证名称或编号")
    issued_date: str = Field(default="", description="开具日期")
    amount:     float = Field(default=0.0, description="单证金额（元），无金额填 0")
    notes:      str = Field(default="", description="关键内容摘要")


class LossItem(BaseModel):
    """单个损失项目。"""
    item:           str   = Field(description="损失项目，如：前保险杠更换、住院医疗费")
    claimed_amount: float = Field(default=0.0, description="该项目索赔金额（元）")
    evidence:       str   = Field(default="", description="对应材料依据（单证名称/条款）")


class ClaimCaseProfile(BaseModel):
    """理赔案件结构化画像——extract_structured 节点的输出目标。"""
    case_no:              str  = Field(default="", description="案件号")
    claimant_name:        str  = Field(default="", description="报案人/被保险人姓名")
    contact:              str  = Field(default="", description="联系电话（掩码后）")
    policy:               PolicyInfo = Field(default_factory=PolicyInfo)
    claim_type:           str  = Field(default="", description="险种：车险/意外险/家财险")
    incident_date:        str  = Field(default="", description="出险日期")
    report_date:          str  = Field(default="", description="报案日期")
    incident_location:    str  = Field(default="", description="出险地点")
    incident_description: str  = Field(default="", description="出险经过原文")
    injury_description:   str  = Field(default="", description="人员伤亡情况，无则填“无”")
    loss_items:           list[LossItem] = Field(default_factory=list, description="损失项目列表")
    claimed_amount:       float = Field(default=0.0, description="索赔总金额（元）")
    documents:            list[ClaimDocument] = Field(default_factory=list, description="已提供单证列表")
    missing_documents:    list[str] = Field(default_factory=list, description="材料清单中缺失的单证")
    prior_claims:         list[str] = Field(default_factory=list, description="历史理赔记录摘要")
    special_notes:        str  = Field(default="", description="特殊约定/批单/既往症等补充说明")

# 二、六维度评审结果
class DimensionScore(BaseModel):
    """单个初审维度结果。"""
    # dimension/weight 由代码层填（来自 SIX_DIMENSIONS），LLM 不用管，给默认值即可
    dimension:   str       = Field(default="", description="维度名称（代码层覆盖，LLM 可留空）")
    score:       int       = Field(description="得分 0-100")
    weight:      float     = Field(default=0.0, description="权重（代码层覆盖，LLM 可填 0）")
    issues:      list[str] = Field(default_factory=list, description="该维度发现的问题列表")
    suggestions: list[str] = Field(default_factory=list, description="补充/核实建议列表")


class IssueItem(BaseModel):
    """单条初审问题。"""
    priority:    str = Field(description="优先级：high / medium / low")
    dimension:   str = Field(description="所属维度")
    description: str = Field(description="问题描述（1句话）")
    location:    str = Field(description="问题在案件材料中的定位，如：医疗票据-住院费-第2项")
    suggestion:  str = Field(description="具体处理建议（补件/核实/调查，可操作）")


class IssueList(BaseModel):
    """IssueItem 列表的包装类。
    为什么要包一层：with_structured_output 要求顶层是「对象」而非「裸列表」，
    所以不能直接让 LLM 返回 list[IssueItem]，要包成 {items: [...]}。"""
    items: list[IssueItem]


class ClaimReviewSummary(BaseModel):
    """案件初审整体意见——generate_summary 节点的输出目标。"""
    recommendation:   str       = Field(
        description="初审建议：pay（建议赔付）/ partial_pay（部分赔付）/ reject（建议拒赔）"
                    "/ supplement（补件）/ investigate（转调查）"
    )
    suggested_amount: float     = Field(default=0.0, description="建议赔付金额（元），非赔付建议填 0")
    risk_level:       str       = Field(description="案件风险等级：high / medium / low")
    key_findings:     list[str] = Field(description="2-3 条核心审核发现")
    next_actions:     list[str] = Field(description="2-3 条后续动作（补件/核实/调查/核赔流转）")
    overall_comment:  str       = Field(description="1-2 句综合初审意见")


class ClaimReviewState(TypedDict):
    """案件智能审核 Agent 完整 State。字段按数据流阶段分组，对应各节点的产出。"""

    # 请求上下文
    messages:       Annotated[list[BaseMessage], add_messages]  # 对话消息（追加合并）
    claimant_id:    str
    tenant_id:      str
    review_id:      str        # claim_reviews 表的 UUID
    case_id:        str        # claim_cases 表的 UUID
    case_file_path: str        # 案件材料 PDF 的 MinIO 路径（遗留字段）
    local_path:     str        # 本地临时文件路径（真正用的）

    # 解析中间结果
    raw_text:       str        # extract_text 产出：案件材料全文
    page_count:     int        # PDF 页数

    # 结构化提取结果
    structured:     Optional[dict]   # extract_structured 产出：ClaimCaseProfile.model_dump()

    # 六维度评审结果
    dimension_scores: list[dict]     # run_six_dimensions 产出：六维度各一条
    weighted_score:   float          # 加权综合得分 0-100

    # 逐条问题诊断
    issues:          list[dict]      # diagnose_issues 产出：IssueItem 列表，按优先级排序

    # 整体初审意见
    summary:         Optional[dict]  # generate_summary 产出：ClaimReviewSummary.model_dump()

    # 降级标记
    fallback_used:    bool
    structured_output: Optional[dict]


if __name__ == '__main__':
    from pydantic import ValidationError

    # ① 嵌套构建一份案件画像，并 dump 成字典
    c = ClaimCaseProfile(
        case_no="CLM2026001",
        claimant_name="张三",
        policy=PolicyInfo(policy_no="P2025-001", product_name="机动车损失保险",
                          insurance_type="车险", coverage_amount=200000, deductible=500),
        claim_type="车险",
        incident_description="车辆停放期间被后方车辆碰撞",
        loss_items=[LossItem(item="前保险杠更换", claimed_amount=3200, evidence="维修定损单")],
    )
    # ② IssueList 包装
    il = IssueList(items=[IssueItem(priority="high", dimension="材料完整性",
                                    description="缺少事故认定书", location="材料清单-第3项",
                                    suggestion="联系报案人补充交警事故认定书")])
    print("案件号:", c.case_no, "| 损失项:", len(c.loss_items))
    print("问题条数:", len(il.items), "| 第一条优先级:", il.items[0].priority)

    # ③ 校验：缺必填字段会报错
    try:
        IssueItem(priority="high")   # 缺 dimension/description/location/suggestion
    except ValidationError as e:
        print("③ 缺必填字段校验:", e.error_count(), "个错误")
