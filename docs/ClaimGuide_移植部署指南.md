# ClaimGuide 移植部署指南

> 适用场景：换一台机器做演示/答辩，或部署到内网服务器。
> 两条路线：**A. 带数据整体搬迁**（保留案件、核赔、知识库）；**B. 干净重建**（只带代码和模型）。
>
> 结论先说：代码很小，**模型 4.6GB**，数据库约 3MB，向量 21 条约 1MB。真正要小心的是模型目录、`.env.local`、数据库 dump、Milvus 集合。

---

## 1. 目标机器准备

| 项 | 要求 |
|---|---|
| Docker Desktop | 含 `docker compose` |
| Python | **3.11**（3.12 可能与 torch / FlagEmbedding 不兼容） |
| Node | 18+（当前用 22 也可以） |
| 内存 | 建议 16GB+（模型 4.6GB + Milvus/Postgres） |
| 磁盘 | 15GB+ |
| GPU | 可选；CPU 能跑，检索/精排会慢一些 |

---

## 2. 需要拷贝的东西

| 内容 | 路径 | 大小 | 说明 |
|---|---|---|---|
| 代码 | 仓库根目录 | 小 | 排除 `node_modules`、`__pycache__`、`dist`、`.git` |
| 模型 | `backend/models/` | **4.6GB** | 已在 `.gitignore`，必须单独拷 |
| 环境变量 | `.env.local` | KB | 含 LLM/JWT/Tavily 密钥，禁止提交 |
| 依赖锁 | `requirements.lock.txt` | KB | 从当前可用环境生成，精确复现 |
| 数据库 | `claimguide.dump` | ~3MB | `pg_dump -Fc` |
| 向量 | `claimguide_knowledge.jsonl` | ~1MB | 21 条，含 dense/sparse |

> 特别注意：`backend/models/classifier/finetune` 是**微调后的分类器**，只下载 base MiniLM 不够，必须整目录拷贝。

---

## 3. 源机器：导出

### 3.1 数据库

当前源机器用的是共享容器 `edu_agent_postgres`；如果你用的是 compose，容器名是 `claimguide_postgres`。

```bash
docker exec edu_agent_postgres pg_dump -U eduagent_user -Fc -d claimguide > claimguide.dump
```

- `-Fc` 是自定义格式，目标机用 `pg_restore` 恢复。
- 导出前最好停掉后端，避免写入中途。

### 3.2 Milvus 集合

```bash
python scripts/export_milvus.py \
  --uri http://localhost:19531 \
  --collection claimguide_knowledge \
  --out claimguide_knowledge.jsonl
```

21 条几秒完成。脚本会把 `embedding`、`sparse_embedding`、`content`、`metadata` 全部导出。

### 3.3 代码、模型、环境

```bash
# 代码（不含依赖和缓存）
tar --exclude=node_modules --exclude=__pycache__ --exclude=dist --exclude=.git \
    -czf claimguide_code.tar.gz .

# 模型单独打包（4.6GB，压缩收益不大，可直接拷目录）
tar -czf claimguide_models.tar.gz backend/models
```

`.env.local` 单独拷，不要放进代码压缩包。

---

## 4. 目标机器：导入

### 4.1 起基础设施

```bash
docker compose --env-file .env.local up -d
docker ps
```

会创建四个容器：

| 容器 | 端口 |
|---|---|
| `claimguide_postgres` | 5433 → 5432 |
| `claimguide_milvus` | 19531 → 19530 |
| `claimguide_etcd` | 内部 2379 |
| `claimguide_minio` | 内部 9000 |

首次启动会自动执行 `scripts/init_db.sql` 建表。马上要 restore dump 也没关系，`pg_restore --clean` 会重建。

如果端口冲突，改 `docker-compose.yml` 的 `ports`，同时改 `.env.local` 的 `DB_PORT` / `MILVUS_PORT`。

### 4.2 恢复数据库

```bash
# Git Bash 载入 .env.local
set -a; source .env.local; set +a

docker exec -i claimguide_postgres pg_restore \
  -U "$DB_USER" -d claimguide \
  --no-owner --no-acl --clean --if-exists < claimguide.dump
```

- `--no-owner --no-acl`：源库用户 `eduagent_user` 在目标机不存在也没关系。
- `--clean --if-exists`：先删旧对象再建，适合恢复到干净的 compose 库。
- `uuid-ossp` 扩展由 dump 里的 `CREATE EXTENSION` 创建；`postgres:15-alpine` 自带 contrib。
- 如果报数据库不存在：先 `docker exec claimguide_postgres psql -U "$DB_USER" -d postgres -c "CREATE DATABASE claimguide;"`。

### 4.3 导入向量

```bash
MILVUS_COLLECTION=claimguide_knowledge PYTHONPATH=. python scripts/init_milvus.py

python scripts/import_milvus.py \
  --uri http://localhost:19531 \
  --collection claimguide_knowledge \
  --in claimguide_knowledge.jsonl
```

> **警告**：`init_milvus.py` 在集合已存在时会 **drop 重建**。只在目标机空集合上执行；已有数据时跳过这一步。

如果没有导出文件，也可以从样例条款重建：

```bash
MILVUS_COLLECTION=claimguide_knowledge PYTHONPATH=. python scripts/build_knowledge_base.py \
  --file samples/policy_auto_sample.md \
  --policy-id 11111111-1111-1111-1111-111111111111 \
  --version 2026 --no-context
```

但这只恢复 19 条条款 chunk，**会丢人工补录的 `qa_resolution`**。要保留就还是用导出/导入。

### 4.4 Python 依赖

```bash
conda create -n claimguide python=3.11 -y
conda activate claimguide
pip install -r requirements.lock.txt
```

为什么用 `requirements.lock.txt` 而不是 `requirements.txt`：

- `requirements.txt` 把 `langgraph` 锁在 `1.0.9`，但当前可用环境是 `1.2.22`；
- `langgraph-checkpoint-postgres==3.2.1` 依赖 `langgraph-checkpoint>=4.3`，两者不匹配；
- lock 是从当前可运行环境 `pip freeze` 出来的，能精确复现。

如果目标机有 NVIDIA GPU：先装对应 CUDA 版本的 `torch`，再装 lock，否则会装成 CPU 版。

模型路径默认是 `backend/models/...`，保持目录结构即可，不需要改代码。

### 4.5 前端

```bash
cd frontend
npm install
npm run dev
```

- Vite 代理默认指向 `http://localhost:8000`；后端不在本机就改 `vite.config.ts`，或设置 `VITE_API_BASE_URL`。
- 生产环境不要跑 dev server：`npm run build`，把 `dist/` 交给 Nginx。

### 4.6 启动后端

```bash
PYTHONPATH=. python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

- Windows 本地用 `127.0.0.1` 即可；服务器/局域网用 `0.0.0.0`。
- **默认单 worker**。每个 worker 都会加载 4.6GB 模型，别盲目 `--workers 4`。

---

## 5. 验收

```bash
curl http://127.0.0.1:8000/health
curl http://localhost:3000/
```

然后：

1. 登录 `claimant01@claimguide.local / Claimant@123456`
2. 问“赔偿时效是多久？”→ 期望 `rag` + 3.4 条款出处
3. 可选：`python scripts/smoke_test_pipeline.py`（会新建一个案件）

---

## 6. 生产部署差异

| 项 | 开发环境 | 生产建议 |
|---|---|---|
| 前端 | Vite dev | `npm run build` + Nginx |
| 后端 | `uvicorn` 单进程 | 1 worker + 反向代理；或拆独立推理服务 |
| HTTPS | 无 | Nginx/Traefik 终止 TLS |
| 密钥 | `.env.local` | 环境变量/密钥管理 |
| CORS | localhost | 只允许前端域名 |
| MCP | 无鉴权 | 加 API key/JWT，或只在内网暴露 |
| 数据 | Docker volume | 定期 `pg_dump` + Milvus 备份 |
| Checkpointer | Postgres | 保持 `CHECKPOINTER_BACKEND=postgres`，`checkpoints` 表随 DB 备份 |

---

## 7. 常见坑

| 坑 | 现象 | 处理 |
|---|---|---|
| 只拷代码 | 启动报模型找不到 | `backend/models` 4.6GB 单独拷 |
| 只下 base MiniLM | 分类效果差/加载失败 | 必须拷 `classifier/finetune` |
| 用 `requirements.txt` | langgraph 版本冲突 | 用 `requirements.lock.txt` |
| 端口冲突 | compose 起不来 | 改 5433/19531 和 `.env.local` |
| 在已有集合上跑 `init_milvus.py` | 向量被清空 | 只在空集合跑；先导出备份 |
| `pg_restore` 报 owner/extension | 恢复失败 | `--no-owner --no-acl`；确认 `uuid-ossp` |
| JWT secret 换了 | 旧 token 全部 401 | 重新登录，或沿用同一个 secret |
| 前端 401 | localStorage 还是旧 key | 清缓存/重新登录 |
| MCP 暴露公网 | 任何人可查任意租户 | 加鉴权/只内网 |
| CPU 推理慢 | QA 4–6s | 接受或上 GPU；别开多 worker |

---

## 8. 一页清单

- [ ] Docker Desktop / Python 3.11 / Node 18+
- [ ] 代码 + `backend/models`（4.6GB）+ `.env.local`
- [ ] `requirements.lock.txt`
- [ ] `claimguide.dump`
- [ ] `claimguide_knowledge.jsonl`
- [ ] `docker compose --env-file .env.local up -d`
- [ ] `pg_restore ... --no-owner --no-acl --clean --if-exists`
- [ ] `init_milvus.py` + `import_milvus.py`
- [ ] `pip install -r requirements.lock.txt`
- [ ] `npm install`
- [ ] 后端 8000 / 前端 3000
- [ ] 登录 + QA + Pipeline 验收
