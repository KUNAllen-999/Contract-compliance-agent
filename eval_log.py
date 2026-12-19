"""Eval 运行记录：写入每次问答的 question / answer / tool / latency 等，供 dashboard 查阅。

需设 EVAL_LOG_ENABLED=1 才会写入；日志路径由 EVAL_LOG_PATH 指定，预设 eval_runs.jsonl。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv


def _path() -> Path:
    load_dotenv()
    p = os.getenv("EVAL_LOG_PATH", "eval_runs.jsonl")
    return Path(p)


def is_enabled() -> bool:
    """是否启用 Eval 记录（EVAL_LOG_ENABLED=1 时才写入）。"""
    load_dotenv()
    return os.getenv("EVAL_LOG_ENABLED", "").strip().lower() in ("1", "true", "yes")


def log_run(
    *,
    question: str,
    answer: str,
    tool_name: str,
    latency_sec: float,
    top_k: int,
    source_count: int,
    chat_id: str | None = None,
    timestamp: str | None = None,
) -> None:
    """写入一笔运行记录（JSONL 一行）。"""
    if not is_enabled():
        return
    ts = timestamp or datetime.now(timezone.utc).isoformat()
    record = {
        "timestamp": ts,
        "question": question,
        "answer": (answer or "")[:5000],  # 截断过长答案
        "tool_name": tool_name,
        "latency_sec": round(latency_sec, 3),
        "top_k": top_k,
        "source_count": source_count,
        "chat_id": chat_id,
    }
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_runs(limit: int = 500) -> list[dict]:
    """读取最近 limit 笔记录（新到旧）。若档案不存在或为空则回传 []。"""
    records, _ = load_runs_with_stats(limit=limit)
    return records


def load_runs_with_stats(limit: int = 500) -> tuple[list[dict], int]:
    """同 load_runs，但额外回传「因 JSON 解析失败被丢弃」的行数。

    回传 (records, dropped)；records 为 dict 新到旧排序。仅计算被视窗内（最近 limit 行）
    的丢弃数，与 records 的来源一致，避免误计旧纪录。
    """
    path = _path()
    if not path.exists():
        return [], 0
    lines: list[str] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                lines.append(line)
    records: list[dict] = []
    dropped = 0
    for line in reversed(lines[-limit:]):
        try:
            records.append(json.loads(line))
        except Exception:
            dropped += 1
            continue
    return records, dropped
