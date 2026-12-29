"""结构化 JSON 日志与全链路 request_id 上下文绑定模块。"""

from __future__ import annotations

import json
import logging
from contextvars import ContextVar, Token
from datetime import datetime, timezone

# 协程/线程隔离的当前请求链路 ID
request_id_ctx: ContextVar[str] = ContextVar("request_id_ctx", default="-")


def set_request_id(req_id: str) -> Token[str]:
    """设置当前请求作用域的 request_id。"""
    return request_id_ctx.set((req_id or "-").strip() or "-")


def reset_request_id(token: Token[str] | None = None) -> None:
    """清理当前请求作用域的 request_id，防止协程/线程池复用串号。"""
    if token is not None:
        try:
            request_id_ctx.reset(token)
            return
        except ValueError:
            pass
    request_id_ctx.set("-")


def get_current_request_id() -> str:
    """读取当前请求链路 ID。"""
    return request_id_ctx.get()


class JsonLogFormatter(logging.Formatter):
    """标准单行 JSON 日志格式化器，自动注入 UTC ISO 时间戳与 ContextVar 中的 request_id。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": get_current_request_id(),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_structured_logging(level: int = logging.INFO) -> None:
    """将应用根日志处理器配置为结构化 JSON 输出（幂等，不重复挂载处理器）。"""
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        root_logger.addHandler(handler)
        return
    for handler in root_logger.handlers:
        handler.setFormatter(JsonLogFormatter())
