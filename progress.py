"""Pipeline 进度回馈：以 ContextVar 为传递介面，让深层函式不必修改签章也能
将阶段讯息推送到上层（例如 SSE streaming endpoint）。

用法：
    # 呼叫端（例如 chat_stream worker）：
    from progress import set_progress_emitter
    def emit(stage, message): event_queue.put(("status", {"stage": stage, "message": message}))
    set_progress_emitter(emit)

    # 任意深层程式：
    from progress import emit_progress
    emit_progress("law_search", "搜寻民法第188条…")
"""
from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Callable, Optional

logger = logging.getLogger(__name__)

ProgressEmitter = Callable[[str, str], None]

_progress_emitter: ContextVar[Optional[ProgressEmitter]] = ContextVar(
    "progress_emitter", default=None
)


def set_progress_emitter(emitter: ProgressEmitter | None) -> None:
    """安装一个 emitter；呼叫端负责在结束时清除（一般用 reset token）。"""
    _progress_emitter.set(emitter)


def emit_progress(stage: str, message: str) -> None:
    """从任意深度推送一则进度讯息；若未安装 emitter 则静默忽略。"""
    emitter = _progress_emitter.get()
    if emitter is None:
        return
    try:
        emitter(stage, message)
    except Exception as e:  # 进度回馈失败不应中断主流程
        logger.debug("progress emitter failed: %s", e)
