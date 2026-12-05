# backend/core/memory.py

import asyncio
from typing import Optional
from langgraph.checkpoint.memory import MemorySaver
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage

from backend.config import get_settings
from backend.core.logger import get_logger

logger = get_logger(__name__)

# Checkpointer：优先 PostgreSQL 持久化，失败时回退进程内
# 核赔的 interrupt 断点必须跨请求、跨进程存活，所以默认用 PostgresSaver；
# 本地没有数据库时可通过 CHECKPOINTER_BACKEND=memory 回退。
_postgres_saver = None
_postgres_attempted = False
_memory_savers: dict[str, MemorySaver] = {}


def _build_postgres_saver():
    """建立 psycopg 连接池并创建 LangGraph 检查点表。

    LangGraph 的异步图调用只认 async checkpointer，而 PostgresSaver 是同步实现。
    这里用一层薄适配把 5 个异步方法桥到线程池，既保留同步连接池的简单性，
    又避免 AsyncConnectionPool 必须在 lifespan 里异步打开的时序问题。
    """
    from psycopg.conninfo import make_conninfo
    from psycopg_pool import ConnectionPool
    from langgraph.checkpoint.postgres import PostgresSaver

    class AsyncPostgresSaverAdapter(PostgresSaver):
        async def aget_tuple(self, config):
            return await asyncio.to_thread(self.get_tuple, config)

        async def alist(self, config, *, filter=None, before=None, limit=None):
            items = await asyncio.to_thread(
                lambda: list(self.list(config, filter=filter, before=before, limit=limit))
            )
            for item in items:
                yield item

        async def aput(self, config, checkpoint, metadata, new_versions):
            return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

        async def aput_writes(self, config, writes, task_id, task_path=""):
            return await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

        async def adelete_thread(self, thread_id):
            return await asyncio.to_thread(self.delete_thread, thread_id)

    s = get_settings()
    conninfo = make_conninfo(
        host=s.db_host, port=s.db_port, dbname=s.db_name,
        user=s.db_user, password=s.db_password,
    )
    pool = ConnectionPool(
        conninfo=conninfo,
        min_size=1,
        max_size=s.checkpointer_pool_size,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    pool.open(wait=True, timeout=10)
    saver = AsyncPostgresSaverAdapter(pool)
    saver.setup()                       # 幂等建表：checkpoints / checkpoint_blobs / checkpoint_writes
    logger.info("memory.postgres_saver_ready", pool_max=s.checkpointer_pool_size)
    return saver


def _get_checkpointer():
    """返回全局 PostgresSaver；不可用时返回 None（由调用方回退 MemorySaver）。"""
    global _postgres_saver, _postgres_attempted
    if _postgres_attempted:
        return _postgres_saver
    _postgres_attempted = True

    backend = get_settings().checkpointer_backend.lower()
    if backend != "postgres":
        logger.info("memory.checkpointer_backend | backend=%s", backend)
        return None

    try:
        _postgres_saver = _build_postgres_saver()
    except Exception as e:
        logger.warning("memory.postgres_saver_failed | fallback=memory error=%s", e)
        _postgres_saver = None
    return _postgres_saver


def get_memory_saver(agent_type: str = "default"):
    """
    获取 LangGraph checkpointer。

    - 默认返回全局 PostgresSaver（断点落库，重启不丢）；
    - 数据库不可用时回退为每个 Agent 独立的 MemorySaver。

    Args:
        agent_type: Agent 标识符，如 "qa" / "claim_review" / "adjudication" / "guidance"
    """
    saver = _get_checkpointer()
    if saver is not None:
        return saver

    if agent_type not in _memory_savers:
        _memory_savers[agent_type] = MemorySaver()
        logger.info("memory.saver_initialized", agent=agent_type)
    return _memory_savers[agent_type]


async def delete_thread_checkpoint(thread_id: str) -> None:
    """删除某个 thread 的全部检查点。

    核赔失败重试前必须调用：同一个 thread_id 残留旧断点会让图从半途恢复，
    而不是从 load_case 重新跑。
    """
    saver = _get_checkpointer()
    if saver is None:
        # 回退模式下没有全局 saver，取 adjudication 的内存实例
        saver = _memory_savers.get("adjudication")
    if saver is None:
        return

    result = saver.adelete_thread(thread_id)
    if asyncio.iscoroutine(result):
        await result
    logger.info("memory.checkpoint_deleted | thread_id=%s", thread_id)


def build_thread_id(user_id: str, session_id: str) -> str:
    """
    构建 LangGraph Checkpointer 使用的 thread_id。

    格式：user_{user_id}_session_{session_id}
    同一用户的不同会话有独立的历史，互不干扰。

    Example:
        build_thread_id("abc123", "xyz789")
        → "user_abc123_session_xyz789"
    """
    return f"user_{user_id}_session_{session_id}"


def build_config(user_id: str, session_id: str) -> dict:
    """
    构建 LangGraph 调用所需的 config 字典。

    用法：
        config = build_config(user_id, session_id)
        result = await graph.ainvoke(state, config=config)

    Returns:
        {"configurable": {"thread_id": "user_xxx_session_yyy"}}
    """
    return {
        "configurable": {
            "thread_id": build_thread_id(user_id, session_id),
        }
    }


def trim_messages_to_window(
    messages: list[BaseMessage],
    window_size: int = 10,
) -> list[BaseMessage]:
    """
    滑动窗口裁剪：保留最近 window_size 轮对话。
    SystemMessage 始终保留在最前，不受 window_size 限制。

    Args:
        messages:    当前完整消息列表
        window_size: 保留的对话轮数（1轮 = 1 Human + 1 AI），默认 10 轮

    Returns:
        裁剪后的消息列表
    """
    system_messages  = [m for m in messages if isinstance(m, SystemMessage)]
    dialogue_messages = [m for m in messages if not isinstance(m, SystemMessage)]
    max_dialogue_messages = window_size * 2   # 1轮 = 2条消息
    """核心业务逻辑"""
    if len(dialogue_messages) <= max_dialogue_messages:
        return messages
    trimmed = dialogue_messages[-max_dialogue_messages:]

    logger.info(
        "memory.window_trimmed",
        original=len(dialogue_messages),
        kept=len(trimmed),
        window_size=window_size,
    )

    return system_messages + trimmed

def should_trigger_summary(
    messages: list[BaseMessage],
    threshold: int = 10,
) -> bool:
    """
    判断对话轮数是否超过阈值，决定是否触发摘要压缩。

    Args:
        messages:  当前消息列表
        threshold: 触发压缩的轮数阈值，默认 10 轮

    Returns:
        True → 需要压缩  [H A H A] -> [1 1 1 1]
    """
    dialogue_count = sum(1 for m in messages if isinstance(m, (HumanMessage, AIMessage)))
    rounds = dialogue_count // 2 # 每轮2条

    return rounds>=threshold

async def compress_to_summary(
    messages: list[BaseMessage],
    existing_summary: Optional[str] = None,
) -> str:
    """
    将历史对话压缩为结构化用户咨询摘要。

    增量压缩：传入 existing_summary 防止已记录内容被重复写入。

    Args:
        messages:         待压缩的历史消息列表
        existing_summary: 上次的摘要（可选）

    Returns:
        压缩后的摘要文本
    """
    from langchain_core.messages import HumanMessage as LCHuman
    from backend.core.llm_factory import get_llm

    SUMMARY_PROMPT = """请将以下保险理赔咨询对话压缩为结构化摘要。

【压缩规则】
必须保留：险种与保单号 / 出险时间地点与经过 / 伤情或损失 / 已提供的单证 / 仍缺失的材料
选择性保留：用户关注的问题 / 已解释的流程节点
可以丢弃：已在上次摘要记录的内容 / 寒暄 / 已解决且无后续影响的问题
注意：不要记录身份证号、银行卡号、完整联系方式等敏感信息

【上一次摘要】
{previous_summary}

【本次新增对话】
{new_conversations}

请直接输出摘要文本，不要加任何前缀。"""

    conversation_text = "\n".join([
        f"{'用户' if isinstance(m, HumanMessage) else 'AI'}：{m.text if hasattr(m, 'text') and not callable(m.text) else str(m.content)}"
        for m in messages
        if isinstance(m, (HumanMessage, AIMessage))
    ])

    prompt_text = SUMMARY_PROMPT.format(
        previous_summary=existing_summary or "（无上次摘要）",
        new_conversations=conversation_text,
    )

    llm = get_llm("summarize")
    response = await llm.ainvoke([LCHuman(content=prompt_text)])
    summary = (
        response.content if isinstance(response.content, str)
        else str(response.content)
    ).strip()

    logger.info(
        "memory.summary_generated",
        input_messages=len(messages),
        summary_length=len(summary),
    )
    return summary

if __name__ == '__main__':
    messages = [SystemMessage(content="你是理赔引导助手")]
    for i in range(1, 7):
        messages.append(HumanMessage(content=f"问题{i}"))
        messages.append(AIMessage(content=f"回答{i}"))
    print(f'messages: {messages}')

    import asyncio
    async def main():
        if should_trigger_summary(messages, threshold=3):
            summary = await compress_to_summary(messages)
            print(f'summary:{summary}')
    asyncio.run(main())
