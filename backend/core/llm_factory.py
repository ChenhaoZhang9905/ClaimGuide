# backend/core/llm_factory.py
# LLM Factory：统一封装大模型调用，按 Agent 类型路由。
# 所有 Agent 必须通过此模块获取模型，禁止直接调用 init_chat_model。

from typing import Type, Any
from pydantic import BaseModel
import httpx
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable

from backend.config import get_settings
from backend.core.logger import get_logger

logger = get_logger(__name__)

# 自定义 httpx 客户端：绕过系统代理。
# Windows 系统代理或 HTTPS_PROXY 会让 DeepSeek 请求经代理后 TLS 握手失败，
# trust_env=False 表示忽略系统代理及相关环境变量。
_HTTP_ASYNC_CLIENT = httpx.AsyncClient(
    trust_env=False,
    timeout=httpx.Timeout(120.0, connect=15.0),
)
_HTTP_SYNC_CLIENT = httpx.Client(
    trust_env=False,
    timeout=httpx.Timeout(120.0, connect=15.0),
)

# Agent 业务类型 → 模型标识符路由表；更换模型只改这里。
_AGENT_MODEL_ROUTING: dict[str, str] = {
    "qa":               "deepseek-chat",
    "claim_review":     "deepseek-chat",
    "adjudication":     "deepseek-chat",
    "guidance":         "deepseek-chat",
    "intent":           "deepseek-chat",
    "summarize":        "deepseek-chat",
}

# 模型标识符 → DeepSeek API 实际接受的 model 名称
_MODEL_ID_MAP: dict[str, str] = {
    "deepseek-chat": "deepseek-v4-flash",
}


class LLMFactory:
    """大模型工厂（统一获取模型的唯一入口）。

    用法：
        llm = LLMFactory.get_llm("qa")
        structured = LLMFactory.get_structured_llm("claim_review", 某Schema)
        response = await llm.ainvoke(messages)
    """

    _instances: dict[str, BaseChatModel] = {}  # 模型实例缓存（缓存键 → 模型）

    @classmethod
    def _get_settings(cls):
        """内部小工具：取配置对象。"""
        return get_settings()

    @classmethod
    def _build_model_kwargs(cls, model_key: str) -> dict[str, Any]:
        """内部方法：组装 init_chat_model 需要的所有参数（DeepSeek 走 OpenAI 兼容接口）。"""
        settings = cls._get_settings()
        model_id = _MODEL_ID_MAP[model_key]

        return {
            "model": model_id,
            "model_provider": "openai",
            "temperature": 0,                      # 评分/核赔场景要求输出稳定
            "api_key": settings.deepseek_api_key,
            "base_url": settings.deepseek_base_url,
            "max_retries": 0,                      # 重试统一由 retry.py 管理
            "http_async_client": _HTTP_ASYNC_CLIENT,
            "http_client": _HTTP_SYNC_CLIENT,
        }

    @classmethod
    def get_llm(
        cls,
        agent_type: str,
        temperature: float = 0,
        streaming: bool = False,
    ) -> BaseChatModel:
        """按 Agent 类型获取模型实例（带缓存）。

        相同 (模型, 温度, 是否流式) 的组合只会创建一次，之后复用。
        """
        if agent_type not in _AGENT_MODEL_ROUTING:
            raise ValueError(
                f"未知 agent_type: '{agent_type}'，"
                f"可用类型：{list(_AGENT_MODEL_ROUTING.keys())}"
            )

        model_key = _AGENT_MODEL_ROUTING[agent_type]
        cache_key = f"{model_key}_{temperature}_{streaming}"

        if cache_key not in cls._instances:
            kwargs = cls._build_model_kwargs(model_key)
            kwargs["temperature"] = temperature
            kwargs["streaming"] = streaming
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}  # 关闭 DeepSeek 思考模式
            llm = init_chat_model(**kwargs)
            cls._instances[cache_key] = llm
            logger.info(
                "llm_factory.model_initialized",
                agent_type=agent_type, model_key=model_key,
                temperature=temperature, streaming=streaming,
            )
        return cls._instances[cache_key]

    @classmethod
    def get_structured_llm(
        cls,
        agent_type: str,
        output_schema: Type[BaseModel],
        temperature: float = 0,
    ) -> Runnable:
        """获取「绑定了结构化输出 Schema」的模型。

        调用它的 ainvoke 后，直接返回一个 output_schema 类型的对象（不是文本）。
        """
        llm = cls.get_llm(agent_type, temperature=temperature)
        # DeepSeek 必须用 function_calling 方式绑定结构化输出
        return llm.with_structured_output(output_schema, method="function_calling")

    @classmethod
    def clear_cache(cls) -> None:
        """清空模型实例缓存（测试时用）。"""
        cls._instances.clear()
        logger.info("llm_factory.cache_cleared")


# 模块级便捷入口，Agent 代码推荐直接 import 这两个函数
def get_llm(agent_type: str, temperature: float = 0, streaming: bool = False) -> BaseChatModel:
    """LLMFactory.get_llm 的便捷入口。"""
    return LLMFactory.get_llm(agent_type, temperature=temperature, streaming=streaming)

def get_structured_llm(agent_type: str, output_schema: Type[BaseModel]) -> Runnable:
    """LLMFactory.get_structured_llm 的便捷入口。"""
    return LLMFactory.get_structured_llm(agent_type, output_schema)

if __name__ == '__main__':
    import asyncio
    from langchain_core.messages import HumanMessage

    async def main():
        llm = get_llm("qa")
        resp = await llm.ainvoke([HumanMessage(content="用一句话介绍 Python")])
        print("DeepSeek 回复:", resp.text)

    asyncio.run(main())
