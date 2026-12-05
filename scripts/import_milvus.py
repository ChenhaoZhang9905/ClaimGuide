"""把 export_milvus.py 导出的 JSONL 导入 Milvus 集合。

前置：
    目标机器先创建同名集合：
    MILVUS_COLLECTION=claimguide_knowledge PYTHONPATH=. python scripts/init_milvus.py

用法：
    python scripts/import_milvus.py \
        --uri http://localhost:19531 \
        --collection claimguide_knowledge \
        --in claimguide_knowledge.jsonl
"""

from __future__ import annotations

import argparse
import json

from pymilvus import MilvusClient

BATCH_SIZE = 50
DEFAULTS = {
    "tenant_id": "tenant_default",
    "chunk_index": 0,
    "document_id": "",
    "policy_id": "",
    "source_name": "",
    "chunk_type": "text",
    "version": "1",
    "updated_at": 0,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--uri", default="http://localhost:19531")
    parser.add_argument("--collection", default="claimguide_knowledge")
    parser.add_argument("--in", dest="input", required=True)
    args = parser.parse_args()

    client = MilvusClient(uri=args.uri)
    if not client.has_collection(args.collection):
        raise SystemExit(
            f"集合不存在：{args.collection}\n"
            "请先运行：MILVUS_COLLECTION=%s PYTHONPATH=. python scripts/init_milvus.py"
            % args.collection
        )

    rows: list[dict] = []
    with open(args.input, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            sparse = row.get("sparse_embedding")
            if isinstance(sparse, dict):
                row["sparse_embedding"] = {int(k): float(v) for k, v in sparse.items()}
            for key, value in DEFAULTS.items():
                if row.get(key) is None:
                    row[key] = value
            rows.append(row)

    for start in range(0, len(rows), BATCH_SIZE):
        client.upsert(args.collection, rows[start:start + BATCH_SIZE])

    print(f"已导入 {len(rows)} 条 → {args.collection}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
