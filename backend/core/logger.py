# backend/core/logger.py
# 全项目的日志工具：在标准库 logging 之上做一层包装，
# 支持「事件名 + 键值对」的结构化日志写法。

import logging
import sys
import os
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(project_root)
from backend.config import get_settings


class _Logger:
    """日志包装类。
    作用：让我们能用 logger.info("事件名", key=value) 这种「结构化」写法，
    而不必每次手动拼字符串。内部仍委托给标准库 logging 真正输出。
    （前缀下划线 _ 表示它是「内部类」，外部应通过下面的 get_logger() 来获取实例）"""

    def __init__(self, name: str):
        self._log = logging.getLogger(name)

    def _fmt(self, event: str, **kw) -> str:
        """内部方法：把「事件名 + 关键字参数」格式化成一行可读字符串。
        例：_fmt("user.login", user_id="u1") → "user.login | user_id='u1'"
        （**kw 表示接收任意多个 key=value 形式的关键字参数，收进一个字典 kw）"""
        if kw:
            return event + " | " + " ".join(f"{k}={v!r}" for k, v in kw.items())
        return event

    def debug(self, event: str, **kw):
        """DEBUG 级别（最详细，调试用）"""
        self._log.debug(self._fmt(event, **kw))

    def info(self, event: str, *args, **kw):
        """INFO 级别（常规信息）。
        兼容两种写法：① logger.info("事件", key=value)；② logger.info("模板 %s", 值)。
        （*args 接收任意多个「位置参数」，用于支持第二种老写法）"""
        if args:                               # 如果传了位置参数，说明是「模板 + 值」的老写法
            self._log.info(event, *args)
        else:
            self._log.info(self._fmt(event, **kw))

    def warning(self, event: str, *args, **kw):
        """WARNING 级别（警告：不影响运行但需注意）"""
        if args:
            self._log.warning(event, *args)
        else:
            self._log.warning(self._fmt(event, **kw))

    def error(self, event: str, **kw):
        """ERROR 级别（错误）。支持传 exc_info=True 把异常堆栈一并打印。"""
        exc_info = kw.pop("exc_info", False)   # 取出并移除，避免出现在格式化输出中
        self._log.error(self._fmt(event, **kw), exc_info=exc_info)

    def critical(self, event: str, **kw):
        """CRITICAL 级别（严重错误）"""
        self._log.critical(self._fmt(event, **kw))


def configure_logging() -> None:
    """全局日志配置函数：整个应用只在启动时（main.py）调用一次。
    负责设定日志格式、级别，并压低第三方库的噪音日志。"""
    settings = get_settings()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
        level=level,
        force=True,                            # 强制覆盖已有的日志配置（否则重复调用 basicConfig 会失效）
    )
    # 下面把几个第三方库的日志级别单独调到 WARNING，屏蔽它们大量的 INFO 噪音，避免刷屏
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> _Logger:
    """对外的工厂函数：每个模块用 get_logger(__name__) 拿到自己的日志器。"""
    return _Logger(name)

configure_logging()
if __name__ == '__main__':
    configure_logging()
    log = get_logger("demo")

    log.info("user.login",user_id="u1",role="adjuster",timeout=100)

    try:
        result = 1/0
    except Exception as e:
            log.error("计算错误", operation="divide", exc_info=True)