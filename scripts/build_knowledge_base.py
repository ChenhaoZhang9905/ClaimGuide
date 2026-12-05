# scripts/build_knowledge_base.py
# ClaimGuide 条款知识库建库脚本：
#   PDF / Markdown → 分块 → Contextual RAG 上下文增强 → BGE-M3 双向量嵌入 → Milvus
#
# 用法：
#   python scripts/build_knowledge_base.py \
#       --file samples/policy_auto_sample.md \
#       --policy-id 11111111-1111-1111-1111-111111111111 \
#       --version 2026
#
# 更新同一份文档时传入上次输出的 --document-id，脚本会先删除旧 chunk 再写入。

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

from langchain_community.document_loaders import PyPDFLoader, TextLoader
from langchain_core.documents import Document
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    MarkdownTextSplitter,
    RecursiveCharacterTextSplitter,
)

# 把项目根目录加入 Python 路径，使得脚本能 import backend.*
sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.core.knowledge_base import (  # noqa: E402
    BGEMEmbedder,
    COLLECTION_NAME,
    DocumentChunk,
    KnowledgeBaseClient,
    generate_chunk_id,
)
from backend.core.llm_factory import get_llm  # noqa: E402

BATCH_SIZE = 12   # BGE-M3 批量推理大小（速度与显存的经验平衡点）
MAX_CONTEXT_CONCURRENCY = 5

_MD_HEADER_SPLITTER = MarkdownHeaderTextSplitter(
    headers_to_split_on=[
        ("#",   "H1"),
        ("##",  "H2"),
        ("###", "H3"),
        ("####", "H4"),
    ],
    strip_headers=False,
)

_CHAR_SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=512,
    chunk_overlap=100,
    separators=["\n\n", "\n", "。", "，", " ", ""],
)

CONTEXTUAL_CHUNK_PROMPT = """\
<document>
{document_text}
</document>

以下是需要在整个文档中定位的 chunk：
<chunk>
{chunk_content}
</chunk>

请用一句简洁的中文，描述这段条款内容在整个保单条款中的位置和作用，以便改善检索效果。
只输出这一句描述，不要加任何前缀或标签。"""


# Step 1：文档加载
def load_document(file_path: str) -> list[Document]:
    """统一文档加载入口，根据扩展名选择 Loader。"""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{file_path}")
    ext = path.suffix.lower()
    if ext == ".pdf":
        loader = PyPDFLoader(file_path)
        pages = loader.load()
        print(f"  [PDF] 加载完成：{len(pages)} 页 ← {path.name}")
        return pages
    if ext in (".md", ".markdown"):
        loader = TextLoader(file_path, encoding="utf-8")
        docs = loader.load()
        print(f"  [MD]  加载完成：{len(docs[0].page_content)} 字符 ← {path.name}")
        return docs
    raise ValueError(
        f"不支持的文件类型：{ext}\n"
        f"当前支持：.pdf / .md / .markdown\n"
        f"提示：可用 markitdown 将 Word/PPT 转换为 .md 后再导入"
    )


# Step 2：分块
def split_pdf_documents(pages: list[Document]) -> list[Document]:
    """PDF 分块：过滤空页 + RecursiveCharacterTextSplitter。"""
    non_empty_pages = [p for p in pages if len(p.page_content.strip()) > 20]
    skipped = len(pages) - len(non_empty_pages)
    if skipped > 0:
        print(f"  过滤空页：{skipped} 页（图片/扫描件页）")

    chunks = _CHAR_SPLITTER.split_documents(non_empty_pages)
    for chunk in chunks:
        filename = Path(chunk.metadata.get("source", "未知文件")).stem
        page_num = chunk.metadata.get("page", 0) + 1
        chunk.metadata["source_name"] = f"{filename} 第{page_num}页"

    print(f"  [PDF] 分块完成：{len(non_empty_pages)} 页 → {len(chunks)} 个 chunk")
    return chunks


def split_markdown_documents(
    docs: list[Document],
    chunk_size: int = 512,
    chunk_overlap: int = 100,
) -> list[Document]:
    """Markdown 分块：按标题层级切分，再按长度二次切分。"""
    splitter = MarkdownTextSplitter(chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    header_chunks: list[Document] = []
    for doc in docs:
        sections = _MD_HEADER_SPLITTER.split_text(doc.page_content)
        source_path = doc.metadata.get("source", "")
        for section in sections:
            section.metadata["source"] = source_path
        header_chunks.extend(sections)

    final_chunks = splitter.split_documents(header_chunks)
    for chunk in final_chunks:
        source_path = chunk.metadata.get("source", "")
        filename = Path(source_path).stem if source_path else "未知文件"
        parts = [
            chunk.metadata.get("H1", ""),
            chunk.metadata.get("H2", ""),
            chunk.metadata.get("H3", ""),
            chunk.metadata.get("H4", ""),
        ]
        parts = [p for p in parts if p]
        chunk.metadata["source_name"] = (
            f"{filename} > {' > '.join(parts)}" if parts else filename
        )

    print(f"  [MD]  分块完成：{len(docs)} 个文件 → {len(final_chunks)} 个 chunk")
    return final_chunks


def split_documents(docs: list[Document], file_path: str) -> list[Document]:
    ext = Path(file_path).suffix.lower()
    if ext == ".pdf":
        return split_pdf_documents(docs)
    if ext in (".md", ".markdown"):
        return split_markdown_documents(docs)
    raise ValueError(f"不支持的文件类型：{ext}")


# Step 2.5：Contextual RAG
async def generate_chunk_context(
    llm,
    document_text: str,
    chunk_content: str,
    semaphore: asyncio.Semaphore,
) -> str:
    """用 LLM 为单个 chunk 生成一句定位描述；失败时返回空字符串。"""
    async with semaphore:
        try:
            from langchain_core.messages import HumanMessage
            prompt = CONTEXTUAL_CHUNK_PROMPT.format(
                document_text=document_text,
                chunk_content=chunk_content,
            )
            resp = await llm.ainvoke([HumanMessage(content=prompt)])
            ctx = (
                resp.text
                if hasattr(resp, "text") and not callable(resp.text)
                else str(resp.content)
            ).strip()
            return ctx
        except Exception as e:
            print(f"   [warning] 上下文生成失败，保留原始 chunk：{e}")
            return ""


async def add_context(
    chunks: list[Document],
    docs: list[Document],
    concurrency: int = MAX_CONTEXT_CONCURRENCY,
) -> list[Document]:
    """并发为所有 chunk 生成上下文描述，拼接到 chunk 文本前方。"""
    full_doc_text = "\n\n".join(d.page_content for d in docs)[:8000]
    llm = get_llm("qa", temperature=0)
    semaphore = asyncio.Semaphore(concurrency)

    contexts = await asyncio.gather(*[
        generate_chunk_context(llm, full_doc_text, c.page_content, semaphore)
        for c in chunks
    ])
    enriched = 0
    for chunk, ctx in zip(chunks, contexts):
        if ctx:
            chunk.page_content = f"{ctx}\n\n{chunk.page_content}"
            enriched += 1

    print(f"  上下文增强完成：{enriched}/{len(chunks)} 个 chunk 已添加描述")
    return chunks


# Step 3：BGE-M3 嵌入
def embed_chunks(
    chunks: list[Document],
    policy_id: str,
    document_id: str,
    tenant_id: str = "tenant_default",
    version: str = "1.0",
) -> list[DocumentChunk]:
    """对 chunk 列表做 BGE-M3 嵌入，返回可写入 Milvus 的 DocumentChunk 列表。"""
    embedder = BGEMEmbedder.get_instance()
    all_doc_chunks: list[DocumentChunk] = []
    total = len(chunks)
    for batch_start in range(0, total, BATCH_SIZE):
        batch = chunks[batch_start: batch_start + BATCH_SIZE]
        texts = [c.page_content for c in batch]
        dense_vecs, sparse_vecs = embedder.encode(texts, batch_size=BATCH_SIZE)
        for i, (chunk, dense, sparse) in enumerate(zip(batch, dense_vecs, sparse_vecs)):
            global_index = batch_start + i
            all_doc_chunks.append(DocumentChunk(
                id=generate_chunk_id(chunk.page_content, document_id, global_index),
                content=chunk.page_content,
                embedding=dense,
                sparse_embedding=sparse,
                policy_id=policy_id,
                document_id=document_id,
                source_name=chunk.metadata.get("source_name", ""),
                chunk_type=chunk.metadata.get("chunk_type", "text"),
                chunk_index=global_index,
                version=version,
                tenant_id=tenant_id,
            ))

        done = min(batch_start + BATCH_SIZE, total)
        print(f"  嵌入进度：{done}/{total}")

    print(f"  嵌入完成：{len(all_doc_chunks)} 个 DocumentChunk")
    return all_doc_chunks


# Step 4：写入 Milvus
def write_to_milvus(doc_chunks: list[DocumentChunk], replace: bool = True) -> None:
    """按 document_id 幂等写入：可选先删旧 chunk，再批量 upsert。"""
    if not doc_chunks:
        print("  ⚠️  无 chunk 可写入，跳过")
        return

    kb = KnowledgeBaseClient()
    document_id = doc_chunks[0].document_id
    if replace:
        print(f"  🗑️  删除旧版本 chunk（document_id={document_id[:8]}…）")
        kb.delete_document_chunks(document_id)

    written = kb.upsert_chunks(doc_chunks)
    print(f"  ✅ 写入完成：{written} 个 chunk → {COLLECTION_NAME}")


# 主流水线
async def build_pipeline(
    file_path: str,
    policy_id: str,
    document_id: str,
    tenant_id: str = "tenant_default",
    version: str = "1.0",
    use_context: bool = True,
) -> None:
    print(f"\n{'=' * 55}")
    print(" ClaimGuide 条款知识库构建")
    print(f" 文件      ：{file_path}")
    print(f" 保单/产品 ：{policy_id}")
    print(f" 文档 ID   ：{document_id}")
    print(f" 租户      ：{tenant_id}")
    print(f" Contextual RAG：{'启用' if use_context else '跳过'}")
    print(f"{'=' * 55}\n")

    print("📖 Step 1/4  读取文档…")
    docs = load_document(file_path)

    print("\n✂️  Step 2/4  智能分块…")
    chunks = split_documents(docs, file_path)

    if use_context and chunks:
        print(f"\n🧠 Step 2.5  Contextual RAG 上下文增强（并发={MAX_CONTEXT_CONCURRENCY}）…")
        chunks = await add_context(chunks, docs)

    print("\n🔢 Step 3/4  BGE-M3 嵌入…")
    doc_chunks = embed_chunks(
        chunks,
        policy_id=policy_id,
        document_id=document_id,
        tenant_id=tenant_id,
        version=version,
    )

    print("\n💾 Step 4/4  写入 Milvus…")
    write_to_milvus(doc_chunks)

    print(f"\n🎉 完成！共处理 {len(doc_chunks)} 个 chunk")
    print(f"   document_id = {document_id}")
    print("   ⚠️  更新此文档时请传入相同的 --document-id")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ClaimGuide 条款知识库建库")
    parser.add_argument(
        "--file",
        default=str(Path(__file__).parent.parent / "samples" / "policy_auto_sample.md"),
        help="条款文档路径（.pdf / .md）",
    )
    parser.add_argument(
        "--policy-id",
        default="11111111-1111-1111-1111-111111111111",
        help="policies 表中的保单/产品 UUID",
    )
    parser.add_argument("--document-id", default=None, help="更新同一文档时传入原 document_id")
    parser.add_argument("--tenant-id", default="tenant_default")
    parser.add_argument("--version", default="2026")
    parser.add_argument("--no-context", action="store_true", help="跳过 Contextual RAG，节省 API 配额")
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    asyncio.run(build_pipeline(
        file_path=args.file,
        policy_id=args.policy_id,
        document_id=args.document_id or str(uuid.uuid4()),
        tenant_id=args.tenant_id,
        version=args.version,
        use_context=not args.no_context,
    ))
