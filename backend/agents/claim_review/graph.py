# backend/agents/claim_review/graph.py
import uuid

from langgraph.graph import StateGraph, START, END

from backend.agents.claim_review.state import ClaimReviewState
from backend.agents.claim_review.nodes import (
    upload_document_node,
    download_document_node,
    extract_text_node,
    extract_structured_node,
    run_six_dimensions_node,
    diagnose_issues_node,
    generate_summary_node,
    save_results_node,
)


def build_claim_review_graph():
    """构建并编译案件智能审核 Agent 的状态图。
    特点：无分支、无 interrupt、无 checkpointer（一次性任务），六维度并行是性能关键路径。"""
    builder = StateGraph(ClaimReviewState)

    builder.add_node("upload_document",      upload_document_node)
    builder.add_node("download_document",    download_document_node)
    builder.add_node("extract_text",         extract_text_node)
    builder.add_node("extract_structured",   extract_structured_node)
    builder.add_node("run_six_dimensions",   run_six_dimensions_node)
    builder.add_node("diagnose_issues",      diagnose_issues_node)
    builder.add_node("generate_summary",     generate_summary_node)
    builder.add_node("save_results",         save_results_node)

    builder.add_edge(START,                  "upload_document")
    builder.add_edge("upload_document",      "download_document")
    builder.add_edge("download_document",    "extract_text")
    builder.add_edge("extract_text",         "extract_structured")
    builder.add_edge("extract_structured",   "run_six_dimensions")
    builder.add_edge("run_six_dimensions",   "diagnose_issues")
    builder.add_edge("diagnose_issues",      "generate_summary")
    builder.add_edge("generate_summary",     "save_results")
    builder.add_edge("save_results",         END)

    # 编译：不传 checkpointer，一次性任务不需要断点恢复
    return builder.compile()


claim_review_graph = build_claim_review_graph()
if __name__ == '__main__':
    import asyncio
    async def main():
        g = build_claim_review_graph()
        g.get_graph().print_ascii()

        result = await g.ainvoke({
            "local_path": "samples/sample_claim.pdf",
            "review_id": str(uuid.uuid4()),
            "case_id": str(uuid.uuid4()),
            "claimant_id": str(uuid.uuid4()),
            "tenant_id": "tenant_default",
        })
        print(result)
    asyncio.run(main())
