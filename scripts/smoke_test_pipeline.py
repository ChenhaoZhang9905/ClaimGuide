"""ClaimGuide Pipeline 端到端冒烟测试。

覆盖链路：
    上传 PDF → Pipeline 自动初审 → 自动核赔预审 → 停在 pending_review
    → 核赔员确认（resume）→ 发布 → Pipeline 标记 published

用法（项目根目录）：
    python scripts/smoke_test_pipeline.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

DEFAULT_BASE = "http://127.0.0.1:8000/api/v1"
DEFAULT_PDF = "samples/claim_auto_sample.pdf"
CLAIMANT = ("claimant01@claimguide.local", "Claimant@123456")
ADJUSTER = ("adjuster01@claimguide.local", "Adjuster@123456")


def login(base: str, username: str, password: str) -> str:
    r = requests.post(f"{base}/auth/login", json={"username": username, "password": password}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def wait_pipeline(base: str, token: str, pipeline_id: str, timeout: int) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        time.sleep(3)
        r = requests.get(f"{base}/pipelines/{pipeline_id}", headers=auth(token), timeout=30)
        r.raise_for_status()
        last = r.json()
        print(f"  {last.get('status'):<15} step={last.get('current_step'):<12} "
              f"review={last.get('review', {}).get('status')} "
              f"adj={last.get('adjudication', {}).get('status')}")
        if last.get("status") in ("awaiting_review", "published", "failed"):
            return last
    raise TimeoutError(f"Pipeline 超时，最后状态：{last.get('status')}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--pdf", default=DEFAULT_PDF)
    parser.add_argument("--claim-type", default="auto")
    parser.add_argument("--policy-no", default="POL-AUTO-2026-001")
    parser.add_argument("--amount", type=float, default=3200)
    parser.add_argument("--timeout", type=int, default=360)
    args = parser.parse_args()

    pdf = Path(args.pdf)
    if not pdf.exists():
        print(f"找不到样例 PDF：{pdf}", file=sys.stderr)
        return 2

    print("① 登录")
    claimant = login(args.base, *CLAIMANT)
    adjuster = login(args.base, *ADJUSTER)
    print("   claimant / adjuster 登录成功")

    print(f"② 启动 Pipeline：{pdf}")
    with pdf.open("rb") as f:
        r = requests.post(
            f"{args.base}/pipelines/claim-process",
            headers=auth(claimant),
            files={"file": (pdf.name, f, "application/pdf")},
            data={"claim_type": args.claim_type, "policy_no": args.policy_no,
                  "claim_amount": str(args.amount)},
            timeout=60,
        )
    r.raise_for_status()
    start = r.json()
    pipeline_id = start["pipeline_id"]
    print(f"   202 pipeline_id={pipeline_id} review_id={start['review_id']}")

    print("③ 等待「初审 → 核赔预审」")
    state = wait_pipeline(args.base, adjuster, pipeline_id, args.timeout)
    if state.get("status") != "awaiting_review":
        print(f"Pipeline 未进入待确认：{state.get('status')} {state.get('error_msg')}", file=sys.stderr)
        return 1

    review = state.get("review") or {}
    adj = state.get("adjudication") or {}
    adj_id = state.get("adjudication_id")
    print(f"   初审 {review.get('weighted_score')} 分 | 建议 {review.get('recommendation')} "
          f"| 问题 {review.get('issues_count')} 条")
    print(f"   核赔 {adj.get('status')} | AI 建议金额 {adj.get('ai_amount')}")

    decision = adj.get("decision") or "supplement"
    approved = float(adj.get("ai_amount") or 0) if decision in ("pay", "partial_pay") else 0.0

    print("④ 人工确认并发布")
    r = requests.post(
        f"{args.base}/adjudications/{adj_id}/confirm",
        headers={**auth(adjuster), "Content-Type": "application/json"},
        json={"action": "approve", "decision": decision, "approved_amount": approved,
              "comment": "smoke_test_pipeline 自动确认"},
        timeout=60,
    )
    r.raise_for_status()

    final = wait_pipeline(args.base, adjuster, pipeline_id, 60)
    if final.get("status") != "published":
        print(f"Pipeline 未发布：{final.get('status')} {final.get('error_msg')}", file=sys.stderr)
        return 1

    print("\n通过：上传 → 初审 → 核赔预审 → 人工确认 → 发布，Pipeline 全链路完成")
    print(json.dumps({
        "pipeline_id": pipeline_id,
        "case_no": final.get("case_no"),
        "review_id": final.get("review_id"),
        "adjudication_id": adj_id,
        "weighted_score": review.get("weighted_score"),
        "review_recommendation": review.get("recommendation"),
        "ai_decision": decision,
        "approved_amount": approved,
        "pipeline_status": final.get("status"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
