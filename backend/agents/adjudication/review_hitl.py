# backend/agents/adjudication/review_hitl.py
"""
interrupt / resume 最小验证脚本（不依赖数据库与大模型）。

运行：
    python -m backend.agents.adjudication.review_hitl
"""

import asyncio

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from backend.agents.adjudication.state import AdjudicationState
from backend.agents.adjudication.nodes import adjuster_review_node

BASE_STATE = {
    "adjudication_id": "adj-test-001",
    "case_id": "case-test-001",
    "tenant_id": "tenant_default",
    "claimant_id": "claimant-001",
    "adjuster_id": "",
    "case_profile": {"case_no": "CLM20261118000001", "claim_type": "auto"},
    "pre_review_summary": {
        "ai_decision": "pay",
        "ai_amount": 2700,
        "overall_score": 88,
        "rationale": ["责任、材料与金额均通过预审"],
    },
    "rule_results": [],
    "clause_results": [],
    "amount_result": {"claimed_amount": 3200, "payable_amount": 2700},
    "risk_flags": [],
    "risk_summary": "未发现高风险项",
    "review_summary": {"recommendation": "pay"},
}


def _build_review_graph():
    """构造只含 adjuster_review_node 的最小测试图。"""
    builder = StateGraph(AdjudicationState)
    builder.add_node("adjuster_review", adjuster_review_node)
    builder.add_edge(START, "adjuster_review")
    builder.add_edge("adjuster_review", END)
    return builder.compile(checkpointer=MemorySaver())


async def atest_review_approve():
    print("\n" + "=" * 55)
    print("【adjuster_review_node】用例① 核赔员直接通过")
    print("=" * 55)

    graph = _build_review_graph()
    config = {"configurable": {"thread_id": "test-approve-001"}}

    snapshot = await graph.ainvoke(BASE_STATE, config=config)
    print(f"图已暂停，展示给核赔员的数据: {snapshot['__interrupt__']}")

    decision = {
        "action": "approve",
        "decision": "pay",
        "approved_amount": 2700,
        "modifications": [],
        "adjuster_id": "adjuster-001",
        "comment": "预审依据充分，同意赔付。",
    }
    final = await graph.ainvoke(Command(resume=decision), config=config)
    print(f"adjuster_decision: {final['adjuster_decision']}")
    print("✅ approve 用例通过")


async def atest_review_modify():
    print("\n" + "=" * 55)
    print("【adjuster_review_node】用例② 核赔员修改金额")
    print("=" * 55)

    graph = _build_review_graph()
    config = {"configurable": {"thread_id": "test-modify-001"}}

    await graph.ainvoke(BASE_STATE, config=config)

    decision = {
        "action": "modify",
        "decision": "partial_pay",
        "approved_amount": 2200,
        "modifications": [
            {"item_type": "amount", "item_key": "amount_calculation",
             "final_score": 60, "comment": "剔除非保险责任范围内的改装件"},
        ],
        "adjuster_id": "adjuster-001",
        "comment": "扣除改装件后部分赔付。",
    }
    final = await graph.ainvoke(Command(resume=decision), config=config)
    print(f"adjuster_decision: {final['adjuster_decision']}")
    print("✅ modify 用例通过")


if __name__ == '__main__':
    asyncio.run(atest_review_approve())
