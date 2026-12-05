# backend/agents/claim_review/prompts.py

# 系统提示：定义 LLM 的「人设」，作为 SystemMessage 放在每次对话最前
SYSTEM_PROMPT = """你是一位经验丰富的财产险理赔审核专家，负责对报案材料与电子化单证做初审。
你的评审严格、客观、可溯源，不给出模糊结论，只给出具体的问题定位、条款依据和处理建议。
你只做审核辅助，不代替核赔员作出最终赔付决定。"""


# 结构化提取（占位符：{case_text}；用于 extract_structured 节点）
EXTRACT_STRUCTURED_PROMPT = """请从以下理赔案件材料文本中提取结构化信息。

【案件材料原文】
{case_text}

【提取要求】
- 完整保留出险经过的原始表述，不要改写或压缩
- 金额一律转为数字（元），无法识别的金额填 0
- 日期统一为 "YYYY-MM-DD"，无法确定时保留原文
- 单证列表按材料中实际出现的单据逐条列出，不要臆造
- missing_documents 只填写按险种通常必备、但材料中确实没有的单证
- 无法提取的文本字段填空字符串 ""，不要填"未知"或"无"
- 涉及身份证号、银行卡号、手机号时，只保留掩码后的形式

【输出格式】
只返回 JSON，不要有任何解释、前缀、markdown 代码块。

{{
  "case_no": "案件号",
  "claimant_name": "报案人姓名",
  "contact": "掩码后的联系电话",
  "policy": {{
    "policy_no": "保单号",
    "product_name": "保险产品名称",
    "insurance_type": "车险/意外险/家财险",
    "insured_name": "被保险人",
    "coverage_amount": 0,
    "deductible": 0,
    "effective_date": "YYYY-MM-DD",
    "expiry_date": "YYYY-MM-DD"
  }},
  "claim_type": "车险/意外险/家财险",
  "incident_date": "YYYY-MM-DD",
  "report_date": "YYYY-MM-DD",
  "incident_location": "出险地点",
  "incident_description": "出险经过原文",
  "injury_description": "人员伤亡情况",
  "loss_items": [
    {{"item": "损失项目", "claimed_amount": 0, "evidence": "对应单证"}}
  ],
  "claimed_amount": 0,
  "documents": [
    {{"doc_type": "报案记录", "doc_name": "单证名称", "issued_date": "YYYY-MM-DD",
      "amount": 0, "notes": "关键内容摘要"}}
  ],
  "missing_documents": ["缺失单证"],
  "prior_claims": ["历史理赔记录摘要"],
  "special_notes": "特殊约定/批单/既往症等"
}}"""


# 六维度评审（占位符：{focus} {structured_summary} {case_text}）
# 用于 run_six_dimensions 节点（按维度键取对应提示）
DIMENSION_REVIEW_PROMPTS = {

    "material_completeness": """请评审以下理赔案件在【材料完整性】维度的表现。

【评审重点】{focus}

【结构化案件摘要】
{structured_summary}

【案件材料原文（前3000字）】
{case_text}

评分标准（0-100分），按该险种必备材料清单逐项核对：
- 90-100：必备单证齐全，关键单证信息完整可核验
- 70-89： 主要单证齐全，缺少少量辅助材料但不影响责任初判
- 50-69： 缺少关键单证（如事故认定书/医疗票据），需补件后才能判断
- 30-49： 仅提供报案文本，核心损失依据缺失
- 0-29：  材料严重不足，无法开展审核""",

    "clause_applicability": """请评审以下理赔案件在【条款适用性】维度的表现。

【评审重点】{focus}

【结构化案件摘要】
{structured_summary}

【案件材料原文（前3000字）】
{case_text}

评分标准（0-100分），核对保险责任条款覆盖情况与责任免除条款：
- 90-100：事故情形明确落入保险责任范围，未触及任何责任免除条款
- 70-89： 基本属于保险责任，但个别条款边界需核赔员确认
- 50-69： 责任范围存在争议，或触发部分免责/免赔约定
- 30-49： 大概率触及责任免除条款，需重点说明依据
- 0-29：  明显不属于保险责任范围
评分时必须指出所依据的条款类型（保险责任/责任免除/释义/条件）。""",

    "liability_reasonableness": """请评审以下理赔案件在【责任认定合理性】维度的表现。

【评审重点】{focus}

【结构化案件摘要】
{structured_summary}

【案件材料原文（前3000字）】
{case_text}

评分标准（0-100分），依据出险经过、事故认定与责任描述的自洽程度：
- 90-100：出险经过完整，事故责任划分有权威认定，因果关系清晰
- 70-89： 经过基本完整，责任描述合理，个别细节需补充
- 50-69： 责任描述含糊，事故成因与损失之间缺乏清晰因果链
- 30-49： 责任认定存在明显矛盾或缺少关键事实
- 0-29：  无法判断事故责任，或描述前后严重冲突""",

    "amount_reasonableness": """请评审以下理赔案件在【金额合理性】维度的表现。

【评审重点】{focus}

【结构化案件摘要】
{structured_summary}

【案件材料原文（前3000字）】
{case_text}

评分标准（0-100分），核对定损/发票金额与报案金额、保险金额、免赔额的关系：
- 90-100：各项金额有单证支撑，合计与索赔金额一致，未超保额
- 70-89： 金额基本合理，个别项目缺少明细但不影响总量
- 50-69： 部分项目金额缺少依据，或与同类损失区间偏差较大
- 30-49： 索赔金额明显超出单证合计或保险金额
- 0-29：  金额无法核验，或存在明显虚高迹象""",

    "document_consistency": """请评审以下理赔案件在【材料一致性】维度的表现。

【评审重点】{focus}

【结构化案件摘要】
{structured_summary}

【案件材料原文（前3000字）】
{case_text}

评分标准（0-100分），只做矛盾检出，不做欺诈定性：
- 90-100：日期逻辑连贯，姓名/车牌/金额在各单证间完全一致
- 70-89： 基本一致，个别字段表述差异可合理解释
- 50-69： 存在日期或金额交叉不一致，需要报案人说明
- 30-49： 多处关键信息矛盾（如事故日期与医疗日期冲突）
- 0-29：  单证之间严重冲突，需转调查核实
若发现矛盾，只描述"哪两份材料、哪个字段、如何不一致"，不得使用"骗保""伪造"等定性表述。""",

    "timeliness_compliance": """请评审以下理赔案件在【时效合规】维度的表现。

【评审重点】{focus}

【结构化案件摘要】
{structured_summary}

【案件材料原文（前3000字）】
{case_text}

评分标准（0-100分），核对报案时效、定损时效与监管/合同要求：
- 90-100：报案、查勘、定损各环节均在约定时效内，记录完整
- 70-89： 主要环节合规，个别节点缺少时间记录
- 50-69： 存在轻微超时，但有合理说明
- 30-49： 关键环节明显超时，可能影响责任认定
- 0-29：  严重超时或无法确认报案时间，存在合规风险""",
}


# 问题诊断（占位符：{structured_summary} {case_text} {raw_issues}）
# 用于 diagnose_issues 节点
DIAGNOSE_ISSUES_PROMPT = """请基于以下信息，生成理赔案件的逐条初审问题清单。

【结构化案件摘要】
{structured_summary}

【案件材料原文（前3000字）】
{case_text}

【各维度已发现问题（参考，可扩充）】
{raw_issues}

输出要求：
1. 每条问题必须定位到具体材料位置（如"医疗票据-住院费-第2项"）
2. 优先级判断标准：
   - high：直接影响赔付结论，如：缺少事故认定书/触及免责条款/金额无依据/关键信息矛盾
   - medium：影响审核效率或金额核定，如：单证信息不全/日期记录缺失
   - low：提示性事项，如：联系方式待更新/非关键单证缺页码
3. 建议必须具体可操作（补件/核实/调查/转核赔），不要写"加强审核"这类空话
4. 去除重复问题，合并相似问题
5. 总数控制在 5-15 条"""


# 整体初审意见（占位符：{structured_summary} {scores_summary}
# {weighted_score} {high_issues} {claim_type}；用于 generate_summary 节点）
GENERATE_SUMMARY_PROMPT = """请生成理赔案件的整体初审意见。

【案件信息摘要】
{structured_summary}

【各维度评分】
{scores_summary}

【综合得分】{weighted_score} / 100

【高优先级问题（最需处理的）】
{high_issues}

【险种】{claim_type}

生成要求：
1. recommendation 只能取以下值：
   - pay：保险责任明确、材料齐全、金额合理，建议赔付
   - partial_pay：属于保险责任但需扣减免赔额/非医保部分/责任比例
   - reject：明确触及责任免除条款，或事故不属于保险责任
   - supplement：关键材料缺失，需补件后重新审核
   - investigate：材料存在明显矛盾或异常，需转调查核实
2. suggested_amount：给出建议赔付金额（元）。仅在 pay/partial_pay 时填写；
   计算口径为 min(索赔金额, 保险金额) - 免赔额，再按责任比例调整；
   其他建议填 0
3. risk_level：high / medium / low
4. key_findings：2-3 条核心审核发现，每条注明依据（单证/条款）
5. next_actions：2-3 条后续动作（补件/核实/调查/转核赔）
6. overall_comment：1-2 句综合初审意见，明确注明本意见为 AI 初审建议、最终以核赔员核定为准"""


# Think 提示（占位符：{dimension_scores_summary} {raw_issues}）
# 用于 diagnose_issues 节点（结构化诊断前的「先想后答」）
DIAGNOSE_THINK_PROMPT = """在生成案件初审问题清单之前，请先进行宏观分析。

【六维度评分汇总】
{dimension_scores_summary}

【已识别的原始问题列表】
{raw_issues}

请分析以下几点（中文，5-8句话）：
1. 本案最核心的审核障碍是什么？（最多2个，直接影响赔付结论）
2. 各维度问题之间是否存在共同原因？（如材料缺失导致责任与金额都无法核验）
3. 报案描述与单证记载之间是否存在关键落差？
4. 哪些问题应列为高优先级，必须由核赔员在出决定前解决？
5. 是否存在需要转调查的异常信号（只描述事实矛盾，不做欺诈定性）？

直接输出分析内容，不加任何前缀标签。"""


# 模块自测：验证占位符填充（不依赖大模型）
if __name__ == "__main__":
    print("六维度数量:", len(DIMENSION_REVIEW_PROMPTS))
    print("维度键:", list(DIMENSION_REVIEW_PROMPTS.keys()))

    p1 = EXTRACT_STRUCTURED_PROMPT.format(case_text="案件号 CLM2026001，车辆停放被撞")
    print("提取提示填充后开头:", repr(p1[:24]))

    p2 = DIMENSION_REVIEW_PROMPTS["material_completeness"].format(
        focus="必备单证是否齐全", structured_summary="案件号：CLM2026001", case_text="材料：报案记录")
    print("material_completeness 填充后含评审重点:", "必备单证是否齐全" in p2)
    print("material_completeness 含评分标准 90-100:", "90-100" in p2)
