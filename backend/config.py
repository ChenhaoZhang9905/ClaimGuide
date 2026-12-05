# backend/config.py
# 全项目唯一的「配置中心」：从 .env.local 读取所有配置项，供任何模块取用。

from pydantic_settings import BaseSettings
from functools import lru_cache
import os, sys
live_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env_local_path = os.path.join(live_path, ".env.local")

class Settings(BaseSettings):

    class Config:
        """Pydantic 的元配置：告诉 BaseSettings 该怎么读取配置。"""
        env_file = env_local_path
        env_file_encoding = "utf-8"
        case_sensitive = False  # 大小写不敏感：环境变量 DB_HOST 能对应字段 db_host
        extra = "ignore"  # .env.local 里多出来的、模型没定义的字段一律忽略（不报错）

    """配置模型：每个类属性对应 .env.local 里的一项配置。
    继承 BaseSettings 后，Pydantic 会自动把同名（大小写不敏感）的配置读进来并转成对应类型。"""

    # 数据库（PostgreSQL）
    db_host: str = "localhost"
    db_port: int = 5433          # 本机 5432 已占用，隔离到 5433
    db_name: str = "claimguide"
    db_user: str                 # 必填，缺失时启动报错
    db_password: str             # 必填

    # LangGraph Checkpointer
    # postgres = 断点持久化（推荐）；memory = 进程内（重启即丢，仅测试用）
    checkpointer_backend: str = "postgres"
    checkpointer_pool_size: int = 5

    @property
    def database_url(self) -> str:
        """把上面几个散件拼成 SQLAlchemy 需要的连接串。
        用 @property 装饰后，可像访问属性一样 settings.database_url 取值，不用加括号调用。"""
        return (
            f"postgresql+asyncpg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    # Milvus 向量库
    milvus_host: str = "localhost"
    milvus_port: int = 19531     # 本机 19530 已占用，隔离到 19531
    # 集合名可配置：与同机其他项目共用 Milvus 时避免集合冲突
    milvus_collection: str = "claimguide_knowledge"

    # 大模型（DeepSeek）
    deepseek_api_key: str = ''   # 必填
    deepseek_base_url: str = ""
    deepseek_model_chat: str = ""
    deepseek_model_coder: str = ""

    # 本地模型权重路径
    reranker_model_path: str = "./models/reranker/bge-reranker-large"    # 精排模型
    classifier_model_path: str = "./models/classifier/all-MiniLM-L6-v2"  # 意图分类模型
    bge_m3_model_path: str = "./models/embedding/bge-m3"                 # 嵌入模型
    finetuned_classifier_path: str="./models/classifier/finetune"

    # JWT 认证
    jwt_secret_key: str                           # 必填：签发登录令牌用的密钥
    jwt_algorithm: str = "HS256"                  # 签名算法
    jwt_access_token_expire_minutes: int = 10080  # 令牌有效期（分钟）

    # MCP Server 地址
    kb_mcp_server_url:  str = "http://localhost:8000/mcp/kb"
    web_search_mcp_url: str = "http://localhost:8000/mcp/web-search"

    # Web 搜索（Tavily 可选；留空则自动用免费的 DuckDuckGo）
    tavily_api_key: str = ""

    # 应用基础配置
    app_env: str = "local"                     # 运行环境标识
    app_debug: bool = False                    # 是否调试模式
    app_host: str = "0.0.0.0"                  # 监听地址
    app_port: int = 8000                       # 监听端口
    log_level: str = "INFO"                    # 日志级别
    default_tenant_id: str = "tenant_default"  # 多租户默认值


@lru_cache()       # 缓存：保证 get_settings() 只创建一次 Settings、只读一次文件
def get_settings() -> Settings:
    """获取全局唯一的配置对象。任何模块要用配置，都调用这个函数。"""
    return Settings()

config = Settings()
if __name__ == '__main__':
   print(Settings().database_url)
