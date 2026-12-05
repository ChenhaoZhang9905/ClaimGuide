# backend/core/retry.py
# 三层兜底机制：自动重试 → Agent 级降级 → 系统级兜底

import asyncio
from functools import wraps
from typing import Callable, Any, Optional

from backend.core.exceptions import (
    LLMAPIError,
    MilvusConnectionError,
    InvalidInputError,
    AuthenticationError,
)
from backend.core.logger import get_logger,configure_logging
logger = get_logger(__name__)

# 可重试：多半是短暂故障（网络抖动、超时），重试一下可能就好
RETRYABLE_ERRORS = (
    LLMAPIError,
    MilvusConnectionError,
    TimeoutError,
    ConnectionError,
)
# 不可重试：重试也没用（输入非法、认证失败），应立即抛出
NON_RETRYABLE_ERRORS = (
    InvalidInputError,
    AuthenticationError,
)

MAX_RETRIES = 2                  # 最多重试 2 次（加上首次 = 共 3 次尝试）
RETRY_DELAYS = [1.0, 3.0]        # 第 1 次重试前等 1 秒，第 2 次前等 3 秒
TIMEOUT_PER_ATTEMPT = 5*60       # 单次调用超时（秒）


def with_retry(agent_type: str = ""):
    """三层兜底装饰器工厂。给异步函数套上「重试 → 降级 → 系统兜底」三层保护。

    用法：
        @with_retry(agent_type="qa")
        async def _invoke():
            return await graph.ainvoke(state, config=config)
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def wrapper(*args, **kwargs) -> Any:

            # 第一层：自动重试
            last_error: Optional[Exception] = None
            for attempt in range(MAX_RETRIES + 1):
                try:
                    result = await asyncio.wait_for(
                        func(*args, **kwargs),
                        timeout=TIMEOUT_PER_ATTEMPT,
                    )
                    if attempt > 0:
                        logger.info("retry.succeeded", agent_type=agent_type, attempt=attempt + 1)
                    return result

                except NON_RETRYABLE_ERRORS as e:    # 不可重试异常：立即抛出，不再重试
                    logger.warning("retry.non_retryable_error", agent_type=agent_type, error=str(e))
                    raise

                except Exception as e:               # 其它（可重试）异常
                    last_error = e
                    if attempt < MAX_RETRIES:
                        delay = RETRY_DELAYS[attempt]
                        logger.warning(
                            "retry.attempt_failed", agent_type=agent_type,
                            attempt=attempt + 1, max_retries=MAX_RETRIES, delay=delay, error=str(e),
                        )
                        await asyncio.sleep(delay)
                    else:                            # 到上限了：记录失败，跳出循环去降级
                        logger.error("retry.all_attempts_failed", agent_type=agent_type, error=str(e))

            # 第二层：Agent 级降级
            try:
                fallback_result = await AgentFallbackHandler.handle(
                    agent_type=agent_type, original_error=last_error,
                )
                logger.info("retry.fallback_succeeded", agent_type=agent_type)
                return fallback_result
            except Exception as fallback_error:      # 连降级都失败
                logger.error("retry.fallback_failed", agent_type=agent_type, error=str(fallback_error))

            # 第三层：系统级兜底
            logger.error("retry.system_fallback", agent_type=agent_type, original_error=str(last_error))
            return _system_fallback_response(agent_type)  # 最后的保底，永远不会再失败
        return wrapper
    return decorator



class AgentFallbackHandler:
    """第二层降级：各 Agent 的专项降级策略（尽量保留核心功能，退化为更简单的实现）。"""

    @classmethod
    async def handle(cls, agent_type: str, original_error: Exception) -> Any:
        """根据 agent_type 选择对应的降级策略。"""
        fallback_map = {
            "qa":           cls._qa_fallback,
            "claim_review": cls._claim_review_fallback,
            "adjudication": cls._adjudication_fallback,
            "guidance":     cls._guidance_fallback,
        }
        handler = fallback_map.get(agent_type)
        if handler:
            return await handler()
        raise original_error                          # 没有对应降级策略，原样抛出（交给系统兜底）

    @classmethod
    async def _qa_fallback(cls) -> dict:
        """条款问答降级：知识库或模型不可用，返回提示语。"""
        logger.info("fallback.qa_service_unavailable")
        return {
            "fallback_used": True,
            "content": "⚠️ 条款知识库暂时不可用，请稍后重试，或联系理赔专员确认。",
            "structured_output": None,
        }

    @classmethod
    async def _claim_review_fallback(cls) -> dict:
        """案件初审降级：标记需人工审核。"""
        logger.info("fallback.claim_review_manual")
        return {
            "fallback_used": True,
            "needs_manual_review": True,
            "content": "案件智能初审暂时不可用，已转人工审核，请核赔员按流程处理。",
            "structured_output": None,
        }

    @classmethod
    async def _adjudication_fallback(cls) -> dict:
        """核赔预审降级：保留人工决策通道。"""
        logger.info("fallback.adjudication_manual")
        return {
            "fallback_used": True,
            "needs_adjuster_review": True,
            "content": "AI 核赔预审暂时不可用，请核赔员直接依据条款与单证作出决定。",
            "structured_output": None,
        }

    @classmethod
    async def _guidance_fallback(cls) -> dict:
        """理赔引导降级：提示人工客服。"""
        logger.info("fallback.guidance_service_unavailable")
        return {
            "fallback_used": True,
            "content": "理赔引导服务暂时不可用，请稍后重试或拨打保险公司官方客服电话。",
            "structured_output": None,
        }


def _system_fallback_response(agent_type: str) -> dict:
    """第三层：系统级兜底。所有降级都失败后返回它，保证用户始终能收到响应。"""
    messages = {
        "qa":           "非常抱歉，条款问答服务暂时不可用，请稍后再试，或联系理赔专员。",
        "claim_review": "非常抱歉，案件初审服务暂时不可用，您的材料已保存，请稍后重试。",
        "adjudication": "非常抱歉，核赔预审服务暂时不可用，请核赔员人工处理。",
        "guidance":     "非常抱歉，理赔引导服务暂时不可用，请稍后再试或联系官方客服。",
    }
    content = messages.get(agent_type, "服务暂时不可用，请稍后再试。")
    return {
        "messages": [],
        "content": content,
        "fallback_used": True,
        "system_fallback": True,                      # 标记：走到了最后一层系统兜底
        "structured_output": None,
    }

if __name__ == '__main__':
    RETRY_DELAYS = [0.0, 0.0]  # 测试时把等待时间清零，不用真等 1s/3s
    configure_logging()
    calls = {"n": 0}

    # 正常成功
    @with_retry(agent_type="qa")
    async def ok():
        return "success"

    # 重试后成功
    @with_retry(agent_type="qa")
    async def fail_twice_then_ok():
        calls["n"] += 1
        if calls["n"] < 3:
            raise LLMAPIError("网络抖动")
        return "recovered"

    # 不可重试异常立即抛出
    @with_retry(agent_type="qa")
    async def non_retryable():
        raise InvalidInputError("输入非法")


    # 三次全败 + 无降级策略 → 第三层系统兜底
    @with_retry(agent_type="")  # 空 agent_type → fallback_map 里找不到 → 直接系统兜底
    async def always_fail():
        raise LLMAPIError("一直失败")


    # 三次全败 + 有降级策略 → 第二层 Agent 降级
    # 以 qa 为代表；claim_review / adjudication / guidance 结构完全相同
    @with_retry(agent_type="qa")
    async def qa_node_always_fail():
        raise LLMAPIError("Milvus 连接超时")


    async def main():
        result = await qa_node_always_fail()
        print(f'result-->{result}')
    asyncio.run(main())