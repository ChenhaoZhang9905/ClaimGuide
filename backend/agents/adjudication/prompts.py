# backend/agents/adjudication/prompts.py

SYSTEM_PROMPT = """你是一位严谨、客观的财产险核赔审核助手，负责在核赔员签字前完成预审。

【审核原则】
- 严格按条款与保单规则判断，不替核赔员作出最终赔付决定
- 每条意见必须给出依据：条款号或案件材料中的具体事实
- 对边界情形保持保守，宁可标记"需人工复核"，不擅自放行
- 只做审核辅助；赔付决定必须由核赔员签字确认，模型不触碰资金"""


CLAUSE_MATCH_PROMPT = """请判断以下理赔案情是否落入给定条款的情形。

【案件摘要】
{case_summary}

【待判断条款】
条款号：{clause_no}
条款类型：{clause_type}（coverage=保险责任 / exclusion=责任免除 / definition=释义 / condition=条件）
条款标题：{clause_title}
条款原文：
{clause_content}

【判断要求】
- applies：coverage 条款填 true 表示属于保险责任；exclusion 条款填 true 表示触发责任免除
- score：0-100，表示你对该判断的把握程度（证据充分给高分，边界模糊给低分）
- opinion：用 1-2 句话说明判断理由
- evidence：引用案情中的具体事实（时间/地点/经过/损失项目），不要编造
- 如果案情信息不足以判断，applies=false，score 低于 50，并在 opinion 中说明缺少什么信息

只输出 JSON，不要加 Markdown 代码块：
{{
  "clause_no": "{clause_no}",
  "clause_title": "{clause_title}",
  "clause_type": "{clause_type}",
  "applies": <true/false>,
  "score": <0-100>,
  "opinion": "<判断说明>",
  "evidence": "<案情事实依据>"
}}"""


CLAUSE_MATCH_THINK_PROMPT = """在判断案情是否落入条款之前，请先梳理事实。

【案件摘要】
{case_summary}

【条款】
{clause_no} {clause_title}（{clause_type}）
{clause_content}

请分析以下几点（中文，3-5句话）：
1. 该条款的核心构成要件是什么？
2. 案情中有哪些事实对应这些要件？哪些要件缺少证据？
3. 是否存在与条款字面相反的事实？
4. 结论更接近"适用"还是"不适用"，把握程度如何？

直接输出分析内容，不加任何前缀标签。"""


RISK_ANALYSIS_PROMPT = """你是一位资深核赔专家，请根据三轨预审结果，识别本案的风险点。

【案件摘要】
{case_summary}

【规则轨结果（硬约束）】
{rule_results}

【条款匹配轨结果】
{clause_results}

【金额核算轨结果】
{amount_result}

【初审报告中的问题清单】
{review_issues}

【分析要求】
1. 风险标记按严重程度排序：high（直接影响赔付结论）/ medium（影响金额或时效）/ low（提示性）
2. 每条风险必须写明依据（哪条规则/哪个条款/哪份材料）
3. 只描述事实与条款冲突，不做"骗保""伪造"等定性
4. 规则轨未通过、免责条款被触发、单证存在矛盾、金额超限，都应列为 high
5. 输出 3-8 条风险标记，不要凑数

只输出 JSON，不要加 Markdown 代码块：
{{
  "risk_flags": [
    {{
      "tag": "<风险标签，如 责任免除/金额超限/单证矛盾/时效超期>",
      "severity": "<high/medium/low>",
      "description": "<风险描述>",
      "evidence": "<依据：规则/条款/材料>",
      "action": "<建议动作：补件/核实/调查/转人工>"
    }}
  ],
  "overall_summary": "<不超过80字的整体风险说明>"
}}"""


PRE_REVIEW_SUMMARY_PROMPT = """请为核赔员生成一段预审摘要。

【规则轨】
{rule_results}

【条款匹配轨】
{clause_results}

【金额核算轨】
{amount_result}

【风险标记】
{risk_flags}

【初审建议】
{review_summary}

生成要求（中文，4-6句话）：
1. 第一句：本案是否属于保险责任、是否触发免责（注明条款）
2. 第二句：金额核算结果（索赔金额、保额、免赔额、建议金额）
3. 第三句：最关键的 1-2 个风险点
4. 第四句：建议核赔员重点核实的事项
5. 最后一句：注明"本摘要为 AI 预审意见，赔付决定以核赔员签字为准"
不要使用 Markdown 标题，直接输出段落。"""


# 模块自测：验证占位符填充（不依赖大模型）
if __name__ == "__main__":
    p = CLAUSE_MATCH_PROMPT.format(
        case_summary="车辆停放期间被撞，索赔 3200 元",
        clause_no="2.1", clause_type="coverage", clause_title="碰撞责任",
        clause_content="保险期间内，被保险机动车因碰撞造成损失，保险人负责赔偿。",
    )
    print("条款匹配提示长度:", len(p))
    print("含条款号:", "2.1" in p)
