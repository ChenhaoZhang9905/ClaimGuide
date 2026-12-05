"""ClaimGuide 端到端冒烟测试。

覆盖链路：
    登录 → 上传案件 PDF（202）→ 轮询六维初审 → 发起核赔（202）
    → 等待 interrupt 挂起（pending_review）→ 人工确认（resume）→ 发布（published）

用法（项目根目录）：
    python scripts/smoke_test.py
    python scripts/smoke_test.py --pdf samples/claim_auto_sample.pdf --keep-going

依赖：requests（项目 conda 环境已安装）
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


def wait_review(base: str, token: str, review_id: str, timeout: int) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        time.sleep(5)
        r = requests.get(f"{base}/claims/reviews/{review_id}", headers=auth(token), timeout=30)
        r.raise_for_status()
        last = r.json()
        print(f"  初审 {last.get('status'):<10} score={last.get('weighted_score')}")
        if last.get("status") in ("done", "failed"):
            return last
    raise TimeoutError(f"初审超时，最后状态：{last.get('status')}")


def wait_adjudication(base: str, token: str, adj_id: str, timeout: int) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        time.sleep(4)
        r = requests.get(f"{base}/adjudications/{adj_id}", headers=auth(token), timeout=30)
        r.raise_for_status()
        last = r.json()
        print(f"  核赔 {last.get('status'):<14} decision={last.get('decision')} amount={last.get('ai_amount')}")
        if last.get("status") in ("pending_review", "published", "failed"):
            return last
    raise TimeoutError(f"核赔超时，最后状态：{last.get('status')}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--pdf", default=DEFAULT_PDF)
    parser.add_argument("--claim-type", default="auto")
    parser.add_argument("--policy-no", default="POL-AUTO-2026-001")
    parser.add_argument("--amount", type=float, default=3200)
    parser.add_argument("--review-timeout", type=int, default=240)
    parser.add_argument("--adjudication-timeout", type=int, default=300)
    args = parser.parse_args()

    pdf = Path(args.pdf)
    if not pdf.exists():
        print(f"找不到样例 PDF：{pdf}", file=sys.stderr)
        return 2

    print("① 登录")
    claimant = login(args.base, *CLAIMANT)
    adjuster = login(args.base, *ADJUSTER)
    print("   claimant / adjuster 登录成功")

    print(f"② 上传案件材料：{pdf}")
    with pdf.open("rb") as f:
        r = requests.post(
            f"{args.base}/claims/upload",
            headers=auth(claimant),
            files={"file": (pdf.name, f, "application/pdf")},
            data={"claim_type": args.claim_type, "policy_no": args.policy_no,
                  "claim_amount": str(args.amount)},
            timeout=60,
        )
    r.raise_for_status()
    up = r.json()
    review_id = up["review_id"]
    case_id = up["case_id"]
    print(f"   202 review_id={review_id} case_id={case_id}")

    print("③ 轮询六维初审")
    review = wait_review(args.base, claimant, review_id, args.review_timeout)
    if review.get("status") != "done":
        print(f"初审失败：{review.get('error_msg')}", file=sys.stderr)
        return 1
    summary = review.get("summary") or {}
    dims = [(d.get("dimension"), d.get("score")) for d in review.get("dimension_scores", [])]
    print(f"   综合分 {review.get('weighted_score')} | 建议 {summary.get('recommendation')}")
    print(f"   六维 {dims}")

    print("④ 发起核赔预审")
    r = requests.post(f"{args.base}/adjudications", headers={**auth(adjuster), "Content-Type": "application/json"},
                      json={"review_id": review_id}, timeout=40)
    r.raise_for_status()
    adj_id = r.json()["adjudication_id"]
    print(f"   202 adjudication_id={adj_id}")

    print("⑤ 等待三轨预审挂起")
    adj = wait_adjudication(args.base, adjuster, adj_id, args.adjudication_timeout)
    if adj.get("status") != "pending_review":
        print(f"核赔未进入 pending_review：{adj.get('status')} {adj.get('error_msg')}", file=sys.stderr)
        return 1
    pre = adj.get("pre_review_summary") or {}
    ai_decision = pre.get("ai_decision") or "supplement"
    ai_amount = float(pre.get("ai_amount") or 0)
    approved = ai_amount if ai_decision in ("pay", "partial_pay") else 0.0
    print(f"   AI 结论 {ai_decision} | 建议金额 {ai_amount} | 风险 {len(adj.get('risk_flags', []))} 条")

    print("⑥ 人工确认并发布")
    r = requests.post(
        f"{args.base}/adjudications/{adj_id}/confirm",
        headers={**auth(adjuster), "Content-Type": "application/json"},
        json={"action": "approve", "decision": ai_decision, "approved_amount": approved,
              "comment": "smoke_test 自动确认"},
        timeout=60,
    )
    r.raise_for_status()

    final = wait_adjudication(args.base, adjuster, adj_id, 60)
    if final.get("status") != "published":
        print(f"发布失败：{final.get('status')} {final.get('error_msg')}", file=sys.stderr)
        return 1

    print("\n通过：上传 → 初审 → 核赔 → 确认 → 发布 全链路完成")
    print(json.dumps({
        "case_id": case_id,
        "review_id": review_id,
        "adjudication_id": adj_id,
        "weighted_score": review.get("weighted_score"),
        "review_recommendation": summary.get("recommendation"),
        "ai_decision": ai_decision,
        "approved_amount": approved,
        "items": len(final.get("items", [])),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
