"""把 Milvus 集合导出为 JSONL（含 dense / sparse 向量）。

用法：
    python scripts/export_milvus.py \
        --uri http://localhost:19531 \
        --collection claimguide_knowledge \
        --out claimguide_knowledge.jsonl

说明：
    - 每行一个 JSON，字段与集合 schema 对齐；
    - 小集合（几万条以内）可直接用；更大规模建议按 offset 分批或使用 Milvus 备份工具。
"""

from __future__ import annotations

import argparse
import json

from pymilvus import MilvusClient

FIELDS = [
    "id", "embedding", "sparse_embedding", "content", "tenant_id",
    "chunk_index", "document_id", "policy_id", "source_name",
    "chunk_type", "version", "updated_at",
]
PAGE_SIZE = 1000


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--uri", default="http://localhost:19531")
    parser.add_argument("--collection", default="claimguide_knowledge")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    client = MilvusClient(uri=args.uri)
    if not client.has_collection(args.collection):
        raise SystemExit(f"集合不存在：{args.collection}")

    total = 0
    offset = 0
    with open(args.out, "w", encoding="utf-8") as f:
        while True:
            rows = client.query(
                collection_name=args.collection,
                filter='id != ""',
                output_fields=FIELDS,
                limit=PAGE_SIZE,
                offset=offset,
                consistency_level="Strong",
            )
            if not rows:
                break
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            total += len(rows)
            offset += len(rows)
            if len(rows) < PAGE_SIZE:
                break

    print(f"已导出 {total} 条 → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
