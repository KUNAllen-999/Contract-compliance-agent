"""集中化 backend logging 设定。

在 `create_app()` 开头呼叫 `configure_logging()` 一次，以后各模组只需：

    import logging
    logger = logging.getLogger(__name__)

即可输出带模组名称、时间戳与 traceback 的结构化 log 至 stderr（被 journald 收走）。

环境变数：
- `LOG_LEVEL`   预设 INFO，可设 DEBUG/WARNING/ERROR
- `LOG_FORMAT`  预设「人类可读」；设 `json` 以后升级结构化 log 时可切换
"""

from __future__ import annotations

import logging
import os
import sys  # noqa: F401

_CONFIGURED = False


def configure_logging() -> None:
    """幂等地设定 root logger。重复呼叫不会增加 handler。"""
    global _CONFIGURED
    if _CONFIGURED:
        return

    level_name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)

    # 清掉前人（uvicorn / streamlit）已经挂上的 root handler，避免重复输出
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)

    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )
    )
    root.addHandler(handler)
    root.setLevel(level)

    # 调低第三方吵杂 logger（可视情况放行）
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    _CONFIGURED = True


def configure_threadpool() -> None:
    """拉高 FastAPI sync-def 共用的 anyio threadpool 上限。

    Chat 端点是同步 def，呼叫 30-120s 的 LLM；预设 40 thread 的 pool 在高并发会饥饿。
    透过环境变数 `API_THREADPOOL_LIMIT` 调整（预设 100）。
    """
    try:
        limit = int(os.getenv("API_THREADPOOL_LIMIT", "100"))
    except (TypeError, ValueError):
        limit = 100
    if limit <= 0:
        return
    try:
        # anyio.to_thread.current_default_thread_limiter 只能在 event loop 内呼叫。
        # 这里改透过环境变数 + anyio 的 capacity 属性于 startup event 设。
        import anyio
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = limit
        logging.getLogger(__name__).info("anyio threadpool limit set to %d", limit)
    except Exception as e:
        logging.getLogger(__name__).warning(
            "Failed to raise anyio threadpool limit: %s", e, exc_info=True
        )
