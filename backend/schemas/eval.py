"""Eval API 契约（对齐 streamlit_app Eval 两页与 eval_log／eval/runs 档案结构）。"""

from typing import Any

from pydantic import BaseModel, Field


class EvalRunEntry(BaseModel):
    """单笔线上运行记录（eval_runs.jsonl 一行）。"""

    timestamp: str | None = None
    question: str = ""
    answer: str = ""
    tool_name: str = ""
    latency_sec: float = 0.0
    top_k: int = 0
    source_count: int = 0
    chat_id: str | None = None


class EvalRunsResponse(BaseModel):
    """GET /api/v1/eval/runs — 与 eval_log.load_runs(limit) 一致（新到旧）。"""

    entries: list[EvalRunEntry] = Field(default_factory=list)
    eval_log_enabled: bool = Field(
        ...,
        description="是否启用写入 EVAL_LOG（与 eval_log.is_enabled() 一致）；不影响读取既有档案。",
    )
    limit: int = Field(default=500, description="本次载入笔数上限")
    dropped_rows: int = Field(
        default=0,
        description="读取时因 JSON 解析失败或结构不合法而被丢弃的列数（仅供前端/运维观察）。",
    )


class EvalConfigResponse(BaseModel):
    """GET /api/v1/eval/config"""

    eval_log_enabled: bool


class EvalBatchListResponse(BaseModel):
    """GET /api/v1/eval/batch/runs"""

    run_ids: list[str] = Field(default_factory=list)
    runs_dir: str = Field(..., description="解析后之批次结果目录（供除错／说明）")


class EvalBatchDetailResponse(BaseModel):
    """GET /api/v1/eval/batch/{run_id}"""

    run_id: str
    metrics: dict[str, Any] | None = None
    results: list[dict[str, Any]] = Field(
        default_factory=list,
        description="run_*_results.jsonl 每行一笔原始 JSON",
    )
    dropped_rows: int = Field(
        default=0,
        description="读取时因 JSON 解析失败或非 dict 被丢弃的列数（仅供观察）。",
    )
