from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    """对齐 `streamlit_app` 呼叫 `answer_with_rag_and_log` 时所带参数。"""

    message: str = Field(..., min_length=1, description="本轮使用者问题（或一键审阅预设句）")
    top_k: int = Field(default=5, ge=1, le=20)
    history: list[ChatMessage] = Field(default_factory=list)
    strict: bool = Field(
        default=False,
        description="True 时等同侧栏「严格只根据知识库回答」；False 时走完整路由",
    )
    chat_id: str | None = None
    rag_scope_chat_id: str | None = Field(
        default=None,
        description="若设定，检索仅限该对话上传之 chunks（对齐「只搜寻此对话上传的档案」）",
    )
    active_source: str | None = Field(
        default=None,
        description="使用者目前正在预览的文件 source 路径；合约审阅时只分析此文件",
    )
    original_question: str | None = None
    clarification_reply: str | None = None
    chart_confirmation_question: str | None = None
    chart_confirmation_reply: str | None = None


class ChunkItem(BaseModel):
    """检索片段；与 rag 流程 `chunks` 一致，允许额外栏位。"""

    model_config = {"extra": "allow"}

    tag: str = ""
    text: str = ""


class RiskCard(BaseModel):
    """结构化合约风险卡片；由 `contract_risk_parser.parse_risk_cards` 从 markdown 拆出。

    * 合约审阅类 tool（`contract_risk_agent` / `contract_risk_with_law_search`）会在
      `ChatResponse.extra.risk_cards` 填入；其他 tool 不填。
    * 前端若收到此栏位会优先用结构化资料渲染，否则 fallback 到 markdown regex parse。
    """

    model_config = {"extra": "allow"}

    id: str
    article: str | None = None
    title: str
    clauseType: str | None = None
    riskLevel: Literal["high", "medium", "low"]
    riskLabel: str | None = Field(default=None, description="原 markdown 文字（高风险/中风险/低风险）")
    quotedText: str | None = None
    reasoning: str | None = None
    suggestion: str | None = None
    lawRefs: list[str] = Field(default_factory=list)
    chunkHint: str | None = None


class ChatResponse(BaseModel):
    answer: str
    sources: list[str]
    chunks: list[ChunkItem]
    tool_name: str
    extra: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Tool-specific metadata. 合约审阅路径会带 `risk_cards: list[RiskCard]`；"
            "其他 tool 可能带 `asked_chart_confirmation` / `chart_query` 等栏位。"
        ),
    )
    latency_sec: float = Field(..., description="本次呼叫耗时（秒），供观测用")
    next_original_question_for_clarification: str | None = Field(
        default=None,
        description="当 tool_name 为 ask_web_vs_rag 时，下一轮请带入 original_question",
    )
    next_chart_confirmation_question: str | None = Field(
        default=None,
        description="当本轮询问是否产图时，下一轮请带入 chart_confirmation_question",
    )
