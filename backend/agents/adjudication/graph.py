# backend/agents/adjudication/graph.py
from langgraph.graph import StateGraph, START, END

from backend.agents.adjudication.state import AdjudicationState
from backend.agents.adjudication.nodes import (
    load_case_node,
    load_policy_context_node,
    run_three_tracks_node,
    aggregate_results_node,
    assess_risk_node,
    notify_adjuster_node,
    adjuster_review_node,
    apply_adjuster_decision_node,
    publish_decision_node,
)
from backend.core.memory import get_memory_saver


def build_adjudication_graph():
    """
    构建核赔决策 Agent 的状态图。

    拓扑：9 节点直线，中间有且只有一个 interrupt 暂停点（adjuster_review）。
          其余 8 个节点在 resume 前后各执行一次，State 由 checkpointer 保存。
    三轨（规则/条款/金额）在 run_three_tracks 节点内并行，图结构不展开。
    """
    builder = StateGraph(AdjudicationState)

    builder.add_node("load_case",              load_case_node)
    builder.add_node("load_policy_context",    load_policy_context_node)
    builder.add_node("run_three_tracks",       run_three_tracks_node)
    builder.add_node("aggregate_results",      aggregate_results_node)
    builder.add_node("assess_risk",            assess_risk_node)
    builder.add_node("notify_adjuster",        notify_adjuster_node)
    builder.add_node("adjuster_review",        adjuster_review_node)
    builder.add_node("apply_adjuster_decision", apply_adjuster_decision_node)
    builder.add_node("publish_decision",       publish_decision_node)

    builder.add_edge(START,                    "load_case")
    builder.add_edge("load_case",              "load_policy_context")
    builder.add_edge("load_policy_context",    "run_three_tracks")
    builder.add_edge("run_three_tracks",       "aggregate_results")
    builder.add_edge("aggregate_results",      "assess_risk")
    builder.add_edge("assess_risk",            "notify_adjuster")
    builder.add_edge("notify_adjuster",        "adjuster_review")
    builder.add_edge("adjuster_review",        "apply_adjuster_decision")
    builder.add_edge("apply_adjuster_decision", "publish_decision")
    builder.add_edge("publish_decision",       END)

    # interrupt/resume 必须依赖 checkpointer 保存暂停点状态
    return builder.compile(checkpointer=get_memory_saver("adjudication"))


adjudication_graph = build_adjudication_graph()


if __name__ == '__main__':
    g = build_adjudication_graph()
    g.get_graph().print_ascii()
