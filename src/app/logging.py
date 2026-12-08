"""结构化日志——每条日志都是一行 JSON，带 requestId，敏感信息不落盘。

规则：
- 全进程唯一的 JSON 格式化器，出问题把同一 requestId 的日志串起来就能还原现场。
- requestId 用 contextvar 存：无 HTTP 依赖，任何模块（脚本/后台任务）都能带上下文。
- 敏感键（密码/令牌/密钥）无论出现在哪一层，一律替换为 "***"；prompt/文档原文
  属于用户数据，禁止整段进日志，只允许记长度、哈希等元信息。
- 业务模块只 get_logger + logger.info(...)，禁止自己 json.dumps 拼日志。
"""

from __future__ import annotations

import json
import logging
import sys
import uuid
from contextvars import ContextVar
from typing import Any

# contextvar：同一个请求处理链路内的所有协程共享同一个值
_request_id: ContextVar[str] = ContextVar("request_id", default="-")

# 命中这些键名（不区分大小写）的值一律脱敏，无论嵌套多深
SENSITIVE_KEYS = frozenset({
    "password", "password_hash", "token", "access_token", "refresh_token",
    "authorization", "api_key", "secret", "openai_api_key", "cookie",
})

# LogRecord 自带属性：extra 里出现这些说明是框架内部字段，不重复输出
_RESERVED_ATTRS = frozenset(vars(logging.LogRecord("x", 0, "x", 0, "x", None, None)).keys()) | {"message", "asctime"}

_REDACTED = "***"
_MAX_VALUE_LEN = 2000  # 单值超长截断，防止 prompt/原文整段进日志


def new_request_id() -> str:
    """短 requestId：够关联日志即可，不需要全局唯一到纳秒级。"""
    return uuid.uuid4().hex[:12]


def set_request_id(value: str | None = None) -> str:
    """设置当前上下文的 requestId；不传则自动生成。Stage 3 中间件每请求调一次。"""
    rid = value or new_request_id()
    _request_id.set(rid)
    return rid


def get_request_id() -> str:
    return _request_id.get()


def redact(data: Any) -> Any:
    """递归脱敏 + 截断。统一模型入口在记录调用参数前先过这里。"""
    return _redact(data, depth=0)


def _redact(data: Any, depth: int) -> Any:
    if depth > 8:
        return "...<too deep>"
    if isinstance(data, dict):
        return {
            _k: (_REDACTED if _k.lower() in SENSITIVE_KEYS else _redact(_v, depth + 1))
            for _k, _v in data.items()
        }
    if isinstance(data, (list, tuple)):
        return [_redact(item, depth + 1) for item in data]
    if isinstance(data, str) and len(data) > _MAX_VALUE_LEN:
        return data[:_MAX_VALUE_LEN] + f"...<truncated {len(data)} chars>"
    return data


class JsonFormatter(logging.Formatter):
    """把一条 LogRecord 序列化成单行 JSON。

    - extra 里传入的字段平铺到顶层（msg、request_id、耗时等都是一等字段）。
    - extra 字段统一过 redact()，防止调用方手滑把敏感 dict 传进来。
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "requestId": get_request_id(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED_ATTRS:
                # 键级脱敏在前：extra 的键直接成为顶层字段，必须在展开处检查
                payload[key] = _REDACTED if key.lower() in SENSITIVE_KEYS else _redact(value, 0)
        if record.exc_info:
            # 堆栈只在异常字段里，整条仍是合法单行 JSON
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    """进程入口调用一次（main.py / scripts），幂等。"""
    root = logging.getLogger()
    if getattr(root, "_kb_saas_configured", False):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    root.setLevel(level)
    # uvicorn 等框架的 handler 会让日志格式开叉，收敛到根配置
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger_obj = logging.getLogger(name)
        logger_obj.handlers.clear()
        logger_obj.propagate = True
    # uvicorn.access 与自研访问日志重复，静音（访问观测只看 app.access）
    logging.getLogger("uvicorn.access").propagate = False
    root._kb_saas_configured = True  # type: ignore[attr-defined]


def get_logger(name: str) -> logging.Logger:
    """业务模块统一入口：logger = get_logger(__name__)。"""
    return logging.getLogger(name)
