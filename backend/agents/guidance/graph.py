# backend/agents/guidance/graph.py

from langgraph.graph import StateGraph, START, END

from backend.agents.guidance.state import GuidanceState, GuidanceStage
from backend.agents.guidance.nodes import (
    load_context_node,
    check_stage_node,
    evaluate_answer_node,
    generate_response_node,
    generate_report_node,
    save_report_node,
    save_memory_node,
)
from backend.core.memory import get_memory_saver


def _route_after_check_stage(state: GuidanceState) -> str:
    """
    check_stage 后的条件路由：
        - 已进入 FINISHED → 生成理赔引导报告
        - 其他阶段 → 正常对话路径
    """
    if state.get("current_stage") == GuidanceStage.FINISHED.value:
        return "generate_report"
    return "evaluate_answer"


def build_guidance_graph():
    """
    构建并编译智能理赔引导 Agent 的 LangGraph 状态图。

    图拓扑（与原四 Agent 的状态机范式保持一致）：
        START → load_context → check_stage
                                   ├─(finished)→ generate_report → save_report → save_memory → END
                                   └─(else)    → evaluate_answer → generate_response → save_memory → END
    """
    builder = StateGraph(GuidanceState)

    builder.add_node("load_context",      load_context_node)
    builder.add_node("check_stage",       check_stage_node)
    builder.add_node("evaluate_answer",   evaluate_answer_node)
    builder.add_node("generate_response", generate_response_node)
    builder.add_node("generate_report",   generate_report_node)
    builder.add_node("save_report",       save_report_node)
    builder.add_node("save_memory",       save_memory_node)

    builder.add_edge(START,                "load_context")
    builder.add_edge("load_context",       "check_stage")

    builder.add_conditional_edges(
        "check_stage",
        _route_after_check_stage,
        {
            "generate_report": "generate_report",
            "evaluate_answer": "evaluate_answer",
        },
    )

    builder.add_edge("evaluate_answer",   "generate_response")
    builder.add_edge("generate_response", "save_memory")
    builder.add_edge("save_memory",       END)

    builder.add_edge("generate_report",   "save_report")
    builder.add_edge("save_report",       "save_memory")

    checkpointer = get_memory_saver("guidance")
    return builder.compile(checkpointer=checkpointer)


guidance_graph = build_guidance_graph()
