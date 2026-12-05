"""
灌入 ClaimGuide 演示数据：保单、条款、理赔引导清单、一个已完成初审的演示案件。

用法：
    conda activate claimguide
    python scripts/seed_claim_data.py

幂等：
    - 保单按固定 ID UPSERT，条款先删后插
    - 引导清单按租户重建
    - 演示案件/初审报告按固定 ID UPSERT
"""

import asyncio
import json

from sqlalchemy import text

from backend.dependencies import AsyncSessionLocal

TENANT = "tenant_default"

POLICY_AUTO = "11111111-1111-1111-1111-111111111111"
POLICY_ACCIDENT = "22222222-2222-2222-2222-222222222222"
POLICY_PROPERTY = "33333333-3333-3333-3333-333333333333"

CASE_DEMO = "c0000001-0000-0000-0000-000000000001"
REVIEW_DEMO = "d0000001-0000-0000-0000-000000000001"


POLICIES = [
    {
        "id": POLICY_AUTO,
        "policy_no": "POL-AUTO-2026-001",
        "product_name": "机动车辆综合保险（尊享版）",
        "insurance_type": "auto",
        "rule_config": {
            "coverage_limit": 200000,
            "deductible": 500,
            "payout_ratio": 0.9,
            "reporting_deadline_days": 10,
            "proof_deadline_days": 30,
            "waiting_period_days": 0,
        },
    },
    {
        "id": POLICY_ACCIDENT,
        "policy_no": "POL-ACC-2026-001",
        "product_name": "个人意外伤害保险（基础版）",
        "insurance_type": "accident",
        "rule_config": {
            "coverage_limit": 300000,
            "deductible": 100,
            "payout_ratio": 0.8,
            "reporting_deadline_days": 10,
            "proof_deadline_days": 30,
            "waiting_period_days": 7,
        },
    },
    {
        "id": POLICY_PROPERTY,
        "policy_no": "POL-HOME-2026-001",
        "product_name": "家庭财产综合保险",
        "insurance_type": "property",
        "rule_config": {
            "coverage_limit": 500000,
            "deductible": 1000,
            "payout_ratio": 0.9,
            "reporting_deadline_days": 7,
            "proof_deadline_days": 30,
            "waiting_period_days": 0,
        },
    },
]


CLAUSES = {
    POLICY_AUTO: [
        ("1.1", "coverage", "碰撞责任",
         "在保险期间内，被保险机动车因碰撞、倾覆造成车辆损失，保险人按照本合同约定负责赔偿。"),
        ("1.2", "coverage", "第三者责任",
         "在使用被保险机动车过程中发生意外事故，致使第三者遭受人身伤亡或财产直接损毁，"
         "依法应由被保险人承担的经济赔偿责任，保险人依照合同约定负责赔偿。"),
        ("1.3", "coverage", "车上人员责任",
         "保险期间内，被保险机动车发生意外事故，致使车上人员遭受人身伤亡，"
         "依法应由被保险人承担的赔偿责任，保险人依照合同约定负责赔偿。"),
        ("2.1", "exclusion", "违法驾驶免责",
         "驾驶人饮酒、吸食或注射毒品、无有效驾驶证、肇事逃逸，或故意制造保险事故的，"
         "保险人不承担赔偿责任。"),
        ("2.2", "exclusion", "自然磨损与改装免责",
         "车辆自然磨损、朽蚀、故障、轮胎单独损坏，以及未通知保险人并经同意后的改装、加装，"
         "保险人不负责赔偿。"),
        ("2.3", "exclusion", "间接损失免责",
         "因保险事故造成的车辆贬值、停驶、营业损失等间接损失，保险人不负责赔偿。"),
        ("3.1", "condition", "报案与查勘义务",
         "发生保险事故后，被保险人应在48小时内通知保险人，并配合查勘、定损。"
         "未及时报案导致损失无法核定的，保险人对无法核定部分不承担赔偿责任。"),
        ("3.2", "condition", "索赔单证",
         "索赔时应提供事故责任认定书、驾驶证、行驶证、维修定损单、维修发票、"
         "现场照片或行车记录仪资料等保险人合理要求的单证。"),
        ("3.3", "condition", "免赔额与责任比例",
         "每次事故在保险金额内按事故责任比例赔付，并扣除合同约定的免赔额。"),
        ("4.1", "definition", "保险金额",
         "保险金额由投保人与保险人协商确定，并在保险单中载明；赔付金额以保险金额为上限。"),
    ],
    POLICY_ACCIDENT: [
        ("1.1", "coverage", "意外身故与伤残",
         "保险期间内，被保险人因遭受意外伤害事故，并自事故发生之日起180日内身故或伤残的，"
         "保险人按约定给付保险金。"),
        ("1.2", "coverage", "意外医疗",
         "被保险人因意外伤害在二级及以上医院接受治疗，实际支出的合理且必要的医疗费用，"
         "保险人在扣除免赔额后按约定比例给付。"),
        ("1.3", "coverage", "意外住院津贴",
         "被保险人因意外伤害住院治疗，保险人按实际住院天数给付住院津贴，"
         "每年累计给付天数以合同约定为限。"),
        ("2.1", "exclusion", "既往症与疾病免责",
         "被保险人投保前已存在的疾病、既往症，以及非因意外伤害导致的疾病治疗，"
         "保险人不承担给付责任。"),
        ("2.2", "exclusion", "高风险活动免责",
         "被保险人从事潜水、跳伞、攀岩、赛车等高风险运动，或醉酒、斗殴期间发生的事故，"
         "保险人不承担给付责任。"),
        ("2.3", "exclusion", "故意行为免责",
         "被保险人故意自伤、自杀、故意犯罪或抗拒依法采取的强制措施导致的伤害，"
         "保险人不承担给付责任。"),
        ("3.1", "condition", "报案时效",
         "被保险人应在意外事故发生后10日内通知保险人；因不可抗力迟延的，应在障碍消除后及时通知。"),
        ("3.2", "condition", "医疗单证",
         "申请医疗费用给付时，应提供诊断证明、门诊病历或住院病历、医疗费用发票及费用清单、"
         "意外事故证明等单证。"),
        ("3.3", "condition", "免赔额与给付比例",
         "意外医疗每次事故扣除免赔额100元后，按80%的比例给付，且不超过合同约定的医疗保额。"),
        ("4.1", "definition", "意外伤害",
         "意外伤害指外来的、突发的、非本意的、非疾病的客观事件为直接且单独原因导致的身体伤害。"),
    ],
    POLICY_PROPERTY: [
        ("1.1", "coverage", "火灾爆炸责任",
         "保险期间内，因火灾、爆炸造成保险标的直接损失，保险人按照合同约定负责赔偿。"),
        ("1.2", "coverage", "水浸与管道破裂",
         "因暴雨、洪水、管道破裂等原因造成保险标的损失，保险人按照合同约定负责赔偿，"
         "但合同另有约定的除外。"),
        ("1.3", "coverage", "盗抢责任",
         "保险标的因遭受外来人员盗抢，并经公安机关立案侦查的，保险人按合同约定负责赔偿。"),
        ("2.1", "exclusion", "地震及其次生灾害",
         "地震、海啸及其次生灾害造成的保险标的损失，保险人不负责赔偿。"),
        ("2.2", "exclusion", "故意行为与重大过失",
         "被保险人及其家庭成员故意行为、重大过失，或房屋长期无人居住且未采取安全措施导致的损失，"
         "保险人不负责赔偿。"),
        ("2.3", "exclusion", "现金与贵重物品限额",
         "现金、有价证券、金银珠宝、字画等贵重物品，除合同另有约定外，保险人不负责赔偿或按限额赔偿。"),
        ("3.1", "condition", "报案与现场保护",
         "保险事故发生后，被保险人应及时通知保险人，并保护现场；盗抢案件应立即向公安机关报案。"),
        ("3.2", "condition", "损失清单与购置凭证",
         "索赔时应提供损失清单、受损物品照片、购置发票或其他价值证明、"
         "消防/公安/物业出具的证明文件。"),
        ("3.3", "condition", "免赔额",
         "每次事故扣除合同约定的免赔额1000元后，在保险金额内按实际损失赔付。"),
        ("4.1", "definition", "保险标的",
         "保险标的指保险单载明的房屋主体、室内装修及室内财产，但不包括合同明确除外的财产。"),
    ],
}


CHECKLIST = [
    # auto
    ("auto", "fact_finding", "确认出险时间、地点与事故经过", True, ["事故经过"]),
    ("auto", "fact_finding", "确认是否报警及事故责任认定情况", True, ["责任认定"]),
    ("auto", "fact_finding", "确认车辆损伤部位与人员伤情", True, ["损失核实"]),
    ("auto", "documents", "交通事故责任认定书", True, ["责任认定"]),
    ("auto", "documents", "驾驶证、行驶证", True, ["身份与驾驶资格"]),
    ("auto", "documents", "维修定损单", True, ["定损"]),
    ("auto", "documents", "维修发票", True, ["费用凭证"]),
    ("auto", "documents", "现场照片或行车记录仪资料", True, ["现场证据"]),
    ("auto", "documents", "保险单/电子保单", True, ["保单信息"]),
    ("auto", "process", "配合查勘定损并按保险公司指引提交材料", True, ["流程配合"]),
    # accident
    ("accident", "fact_finding", "确认意外发生的时间、地点与原因", True, ["事故经过"]),
    ("accident", "fact_finding", "确认伤情、就医医院与费用情况", True, ["医疗信息"]),
    ("accident", "fact_finding", "确认是否涉及第三方责任", True, ["责任认定"]),
    ("accident", "documents", "诊断证明", True, ["医疗单证"]),
    ("accident", "documents", "门诊病历或住院病历", True, ["医疗单证"]),
    ("accident", "documents", "医疗费用发票及费用清单", True, ["费用凭证"]),
    ("accident", "documents", "意外事故证明", True, ["事故证明"]),
    ("accident", "documents", "保险单/电子保单", True, ["保单信息"]),
    ("accident", "process", "治疗结束后提交完整医疗单证申请给付", True, ["流程配合"]),
    # property
    ("property", "fact_finding", "确认出险时间、地点与损失原因", True, ["事故经过"]),
    ("property", "fact_finding", "确认受损财物清单与大致价值", True, ["损失核实"]),
    ("property", "fact_finding", "确认是否报警及是否涉及第三方责任", True, ["责任认定"]),
    ("property", "documents", "公安报案回执或消防证明", True, ["事故证明"]),
    ("property", "documents", "现场照片或视频", True, ["现场证据"]),
    ("property", "documents", "损失清单", True, ["损失核实"]),
    ("property", "documents", "购置发票或其他价值凭证", True, ["费用凭证"]),
    ("property", "documents", "物业出具的事故证明", False, ["辅助证明"]),
    ("property", "documents", "保险单/电子保单", True, ["保单信息"]),
    ("property", "process", "配合查勘定损并等待核赔结论", True, ["流程配合"]),
    # general
    ("general", "fact_finding", "确认出险时间、地点与经过", True, ["事故经过"]),
    ("general", "documents", "保险单/电子保单", True, ["保单信息"]),
    ("general", "documents", "事故证明或报案回执", True, ["事故证明"]),
    ("general", "documents", "损失清单及相关凭证", True, ["损失核实"]),
    ("general", "process", "按保险公司指引提交材料并配合查勘", True, ["流程配合"]),
]


CASE_STRUCTURED = {
    "case_no": "CLM20261118000001",
    "claimant_name": "张三",
    "contact": "138****0000",
    "policy": {
        "policy_no": "POL-AUTO-2026-001",
        "product_name": "机动车辆综合保险（尊享版）",
        "insurance_type": "auto",
        "insured_name": "张三",
        "coverage_amount": 200000,
        "deductible": 500,
        "effective_date": "2026-01-01",
        "expiry_date": "2026-12-31",
    },
    "claim_type": "auto",
    "incident_date": "2026-11-10",
    "report_date": "2026-11-11",
    "incident_location": "杭州市西湖区文三路停车场",
    "incident_description": "车辆夜间停放在小区地面停车场，次日发现左前门及左前翼子板被其他车辆碰撞，"
                            "肇事车辆已驶离。已报警并取得交警出具的事故证明。",
    "injury_description": "无人员伤亡",
    "loss_items": [
        {"item": "左前门钣金喷漆", "claimed_amount": 1800, "evidence": "维修厂定损单"},
        {"item": "左前翼子板更换", "claimed_amount": 1400, "evidence": "维修厂定损单"},
    ],
    "claimed_amount": 3200,
    "documents": [
        {"doc_type": "police", "doc_name": "道路交通事故证明", "issued_date": "2026-11-10", "amount": None,
         "notes": "交警出具，载明肇事车辆逃逸"},
        {"doc_type": "invoice", "doc_name": "维修定损单", "issued_date": "2026-11-12", "amount": 3200,
         "notes": "维修厂盖章"},
        {"doc_type": "other", "doc_name": "现场照片", "issued_date": "2026-11-11", "amount": None,
         "notes": "含车辆损伤部位及停放位置"},
    ],
    "missing_documents": ["维修发票"],
    "prior_claims": [],
    "special_notes": "肇事车辆逃逸，需核实是否属于保险责任范围。",
}

CASE_SUMMARY = {
    "recommendation": "pay",
    "suggested_amount": 2380,
    "risk_level": "medium",
    "key_findings": [
        "保单在保险期间内，碰撞属于车损险保险责任",
        "已取得交警事故证明，肇事车辆逃逸不影响车损险赔付",
        "维修定损单金额 3200 元，缺维修发票，需补件后赔付",
    ],
    "next_actions": ["补充维修发票", "核对事故证明与现场照片一致性", "按责任比例及免赔额核算赔付金额"],
    "overall_comment": "案件事实清楚，碰撞责任成立；材料基本齐全，补齐维修发票后可进入核赔。",
}

CASE_ISSUES = [
    {"priority": "high", "dimension": "material_completeness",
     "description": "缺少维修发票，无法确认实际维修支出", "location": "单证清单",
     "suggestion": "请报案人补充维修发票原件或电子发票"},
    {"priority": "medium", "dimension": "document_consistency",
     "description": "定损单金额与索赔金额一致，但缺少发票交叉验证", "location": "定损单",
     "suggestion": "取得发票后核对金额与定损单是否一致"},
]

CASE_SCORES = {
    "weighted_score": 86,
    "dimension_scores": [
        {"dimension": "material_completeness", "score": 80, "weight": 0.25, "issues": ["缺少维修发票"], "suggestions": ["补件"]},
        {"dimension": "clause_applicability", "score": 95, "weight": 0.25, "issues": [], "suggestions": []},
        {"dimension": "liability_reasonableness", "score": 90, "weight": 0.20, "issues": [], "suggestions": []},
        {"dimension": "amount_reasonableness", "score": 82, "weight": 0.15, "issues": ["待发票核验"], "suggestions": ["核对发票"]},
        {"dimension": "document_consistency", "score": 85, "weight": 0.10, "issues": [], "suggestions": []},
        {"dimension": "timeliness_compliance", "score": 100, "weight": 0.05, "issues": [], "suggestions": []},
    ],
}


async def main():
    async with AsyncSessionLocal() as session:
        # 1) 保单
        for p in POLICIES:
            await session.execute(
                text("""
                    INSERT INTO policies
                        (id, tenant_id, policy_no, product_name, insurance_type, version,
                         effective_date, expiry_date, rule_config, is_active)
                    VALUES
                        (:id, :tenant, :policy_no, :product_name, :insurance_type, '2026',
                         '2026-01-01', '2026-12-31', :rule_config, TRUE)
                    ON CONFLICT (id) DO UPDATE
                        SET product_name = EXCLUDED.product_name,
                            insurance_type = EXCLUDED.insurance_type,
                            rule_config = EXCLUDED.rule_config,
                            is_active = TRUE,
                            updated_at = NOW()
                """),
                {
                    "id": p["id"], "tenant": TENANT, "policy_no": p["policy_no"],
                    "product_name": p["product_name"],
                    "insurance_type": p["insurance_type"],
                    "rule_config": json.dumps(p["rule_config"], ensure_ascii=False),
                },
            )
            await session.execute(
                text("DELETE FROM policy_clauses WHERE policy_id = :pid"),
                {"pid": p["id"]},
            )
            for no, ctype, title, content in CLAUSES[p["id"]]:
                await session.execute(
                    text("""
                        INSERT INTO policy_clauses
                            (id, policy_id, clause_no, clause_type, title, content)
                        VALUES
                            (gen_random_uuid(), :policy_id, :clause_no, :clause_type, :title, :content)
                    """),
                    {
                        "policy_id": p["id"], "clause_no": no,
                        "clause_type": ctype, "title": title, "content": content,
                    },
                )

        # 2) 引导清单（按租户重建）
        await session.execute(
            text("DELETE FROM guidance_checklist WHERE tenant_id = :tenant"),
            {"tenant": TENANT},
        )
        for claim_type, stage, content, required, tags in CHECKLIST:
            await session.execute(
                text("""
                    INSERT INTO guidance_checklist
                        (id, tenant_id, claim_type, stage, content, required, tags, is_active)
                    VALUES
                        (gen_random_uuid(), :tenant, :claim_type, :stage, :content,
                         :required, :tags, TRUE)
                """),
                {
                    "tenant": TENANT, "claim_type": claim_type, "stage": stage,
                    "content": content, "required": required,
                    "tags": json.dumps(tags, ensure_ascii=False),
                },
            )

        # 3) 演示案件 + 初审报告（归属 claimant01）
        claimant = (await session.execute(
            text("SELECT id FROM users WHERE email = :email AND tenant_id = :tenant"),
            {"email": "claimant01@claimguide.local", "tenant": TENANT},
        )).mappings().fetchone()

        if claimant:
            await session.execute(
                text("""
                    INSERT INTO claim_cases
                        (id, tenant_id, case_no, claimant_id, policy_id, policy_no,
                         claim_type, incident_date, reported_at, claim_amount,
                         description, status)
                    VALUES
                        (:id, :tenant, :case_no, :claimant_id, :policy_id, :policy_no,
                         'auto', '2026-11-10', '2026-11-11 09:30:00+08', 3200,
                         '车辆停放期间被撞，肇事车辆逃逸', 'reviewing')
                    ON CONFLICT (id) DO UPDATE
                        SET claimant_id = EXCLUDED.claimant_id,
                            policy_id = EXCLUDED.policy_id,
                            policy_no = EXCLUDED.policy_no,
                            updated_at = NOW()
                """),
                {
                    "id": CASE_DEMO, "tenant": TENANT,
                    "case_no": "CLM20261118000001",
                    "claimant_id": claimant["id"],
                    "policy_id": POLICY_AUTO, "policy_no": "POL-AUTO-2026-001",
                },
            )
            await session.execute(
                text("""
                    INSERT INTO claim_reviews
                        (id, tenant_id, case_id, claimant_id, case_file_path,
                         structured_data, scores, issues, summary, status)
                    VALUES
                        (:id, :tenant, :case_id, :claimant_id, 'demo/auto_case.pdf',
                         :structured, :scores, :issues, :summary, 'done')
                    ON CONFLICT (id) DO UPDATE
                        SET structured_data = EXCLUDED.structured_data,
                            scores = EXCLUDED.scores,
                            issues = EXCLUDED.issues,
                            summary = EXCLUDED.summary,
                            status = 'done',
                            updated_at = NOW()
                """),
                {
                    "id": REVIEW_DEMO, "tenant": TENANT, "case_id": CASE_DEMO,
                    "claimant_id": claimant["id"],
                    "structured": json.dumps(CASE_STRUCTURED, ensure_ascii=False),
                    "scores": json.dumps(CASE_SCORES, ensure_ascii=False),
                    "issues": json.dumps(CASE_ISSUES, ensure_ascii=False),
                    "summary": json.dumps(CASE_SUMMARY, ensure_ascii=False),
                },
            )
            # 知识闭环演示：一条低置信度条款问题进入待补充队列
            await session.execute(
                text("""
                    INSERT INTO knowledge_pending_queue
                        (id, tenant_id, question, asked_by, policy_id, confidence, status)
                    VALUES
                        ('f0000001-0000-0000-0000-000000000001', :tenant,
                         '车辆停放期间被撞但找不到肇事方，本保单能赔多少？',
                         :asked_by, :policy_id, 0.42, 'pending')
                    ON CONFLICT (id) DO UPDATE
                        SET question = EXCLUDED.question,
                            confidence = EXCLUDED.confidence,
                            status = 'pending'
                """),
                {
                    "tenant": TENANT,
                    "asked_by": claimant["id"],
                    "policy_id": POLICY_AUTO,
                },
            )

        await session.commit()

        policy_count = (await session.execute(
            text("SELECT COUNT(*) FROM policies WHERE tenant_id = :t"), {"t": TENANT}
        )).scalar()
        clause_count = (await session.execute(
            text("""
                SELECT COUNT(*) FROM policy_clauses pc
                JOIN policies p ON p.id = pc.policy_id
                WHERE p.tenant_id = :t
            """),
            {"t": TENANT},
        )).scalar()
        checklist_count = (await session.execute(
            text("SELECT COUNT(*) FROM guidance_checklist WHERE tenant_id = :t"),
            {"t": TENANT},
        )).scalar()

    print("✅ ClaimGuide 演示数据写入完成")
    print(f"   保单 {policy_count} 份，条款 {clause_count} 条，引导清单 {checklist_count} 项")
    print(f"   演示案件 {CASE_DEMO}（初审报告 {REVIEW_DEMO}，状态 done）")
    print("   知识闭环：1 条低置信度问题已进入待补充队列")
    print("   报案人 claimant01 可直接查看；核赔员 adjuster01 可基于该初审发起核赔。")


if __name__ == "__main__":
    asyncio.run(main())
