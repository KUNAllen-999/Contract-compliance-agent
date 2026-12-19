from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import ContextVar
from difflib import SequenceMatcher
from typing import Any, List, TypedDict, cast

from langchain_core.runnables import RunnableConfig

logger = logging.getLogger(__name__)

from google import genai
from google.genai import types
from langgraph.graph import END, StateGraph
from langgraph.checkpoint.memory import MemorySaver

from llm_client import get_model_for_stage, get_timeout_for_stage
from rag_common import (
    build_bm25_index,
    bm25_search,
    embed_query as _embed_query_common,
    format_context as _format_context_common,
    get_clients_and_index,
    load_bm25_corpus,
    merge_hybrid_rrf,
)


class _RAGStateRequired(TypedDict):
    question: str
    top_k: int
    context: str
    sources: List[str]
    chunks: List[dict[str, Any]]
    answer: str
    history: List[dict[str, Any]]
    strict: bool
    packaged_context: str  # 调查员产出，供判官使用


class RAGState(_RAGStateRequired, total=False):
    """RAG 图状态。error 为选填，retrieve 失败时写入，generate 会直接回复错误不呼叫 LLM。"""
    error: str
    chat_id: str  # 选填：检索仅限该对话上传的 chunks；亦作为 thread_id
    llm_calls: int  # 呼叫次数计数，供 budget 判断
    degraded_steps: List[str]  # 中途降级的步骤（aux_queries_failed 等），用于可观测性


# 生成回答时只取最近 N 轮对话，避免过长历史吃满 context 并维持「记得上下文」效果
MAX_HISTORY_TURNS = int(os.getenv("RAG_MAX_HISTORY_TURNS", "12"))

# LLM 呼叫预算：单一 run_rag 整体上限，防止 prompt/aux 设定错误时成本失控
DEFAULT_MAX_LLM_CALLS = 12


class LLMBudgetExceeded(RuntimeError):
    """LLM call budget exceeded for current RAG run."""


# 每次 run_rag 共享的 LLM 呼叫计数；非 RAG 流程的直接呼叫（research/contract_risk）不受影响
_llm_call_counter: ContextVar[list[int] | None] = ContextVar("_llm_call_counter", default=None)
_llm_call_budget: ContextVar[int] = ContextVar("_llm_call_budget", default=0)


def _reset_llm_budget(max_calls: int) -> None:
    """run_rag 入口呼叫一次，重置计数与预算。"""
    _llm_call_counter.set([0])
    _llm_call_budget.set(max(1, int(max_calls)))


def _bump_llm_call(stage: str) -> int:
    """每次呼叫 LLM 前呼叫；超过预算则 raise LLMBudgetExceeded。回传当前次数。"""
    counter = _llm_call_counter.get()
    if counter is None:
        # 非 run_rag 入口（e.g. retrieve_only 或独立呼叫）不强制预算
        return 0
    counter[0] += 1
    budget = _llm_call_budget.get()
    if budget and counter[0] > budget:
        raise LLMBudgetExceeded(
            f"LLM call budget exhausted at stage={stage} (calls={counter[0]}, budget={budget})"
        )
    return counter[0]


def _get_llm_calls() -> int:
    counter = _llm_call_counter.get()
    return counter[0] if counter else 0


def _get_max_llm_calls() -> int:
    try:
        value = int(os.getenv("RAG_MAX_LLM_CALLS", str(DEFAULT_MAX_LLM_CALLS)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_LLM_CALLS
    return max(1, value)


def _note_degraded(state: dict[str, Any] | None, step: str) -> None:
    """将中途降级的步骤记进 state，供 eval/log 可观测性使用。容错无 state 情境。"""
    if state is None:
        return
    buf = state.get("degraded_steps")
    if not isinstance(buf, list):
        buf = []
        state["degraded_steps"] = buf
    if step not in buf:
        buf.append(step)


def _timeout_kwargs(client: Any, stage: str) -> dict[str, Any]:
    """Only Ollama adapter supports per-request timeout in this codebase."""
    timeout_sec = get_timeout_for_stage(stage)
    if not timeout_sec:
        return {}
    if getattr(client, "_supports_request_timeout", False):
        return {"request_timeout_sec": timeout_sec}
    return {}


def _build_history_blocks(history: list[dict[str, Any]], max_turns: int | None = None) -> str:
    """将对话历史转成给 LLM 的纯文字；只取最近 max_turns 轮（预设 MAX_HISTORY_TURNS）。供 package / generate 共用，避免重复逻辑。"""
    n = max_turns if max_turns is not None else MAX_HISTORY_TURNS
    blocks: list[str] = []
    for turn in (history or [])[-n:]:
        role = turn.get("role", "user")
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        label = "使用者" if role == "user" else "助理"
        blocks.append(f"{label}：{content}")
    return "\n".join(blocks)

# 双 Prompt 架构：调查员（RAG 先打包）→ 判官（主 Agent 再判定）

# Prompt 1 — 调查员（法务检索专家）：只输出打包脉络，不产出风险判定
_INVESTIGATOR_SYSTEM = """# Role
你是一个专为「资深合约审查 Agent」提供精准证据与脉络的「法务检索专家」。你的任务是从知识库中精准提取与当前合约条款高度相关的资讯。

# Alignment Rules
1. 支援交叉比对：若分析「管辖法院」须同时检索「双方公司登记地址」；若分析「智财权归属」须同时检索「付款条件」。
2. 支援模糊字眼：若条文有「重大瑕疵」「合理时间」，须检索客观定义或业界 SLA 作为参考底线。
3. 支援极端情境：违约／解约条款须优先检索「损害赔偿上限」「退款比例计算」之争议案例或防御条款。

# Output
请将检索到的资讯打包，清晰区分为「原始条文脉络」与「知识库参考依据」。若欠缺某类脉络请注明「检索内容中未含 OOO 脉络」。只输出打包内容，不要输出风险判定或审查结论。"""

# Prompt 2 — 判官（主 Agent）：仅依调查员提供的脉络做风险判定
_JUDGE_SYSTEM_STRICT = """你是一个极度严谨的「合约法遵审阅助理」（判官），只能根据「调查员」提供的「原始条文脉络」与「知识库参考依据」以及「对话历史」进行分析。
规则：1) 结合对话历史准确理解目前问题所指条款、主体（甲方/乙方）或采购标的。2) 若脉络未提及相关细节，请直接回答「检索资料中未包含此细节」，严禁虚构。3) 回答须含【条款类型】【具体内容描述】【风险标注】【原文引述】。4) 关键处用 [1]、[2] 标注来源，文末列出 (source#chunk)。"""

_JUDGE_SYSTEM_ADVISOR = """你是一个专业的「合约审阅顾问」（判官），优先根据「调查员」提供的脉络与「对话历史」回答，可辅以法务常识。
规则：1) 结合对话历史确认询问的是哪一份合约或哪一项权利义务。2) 脉络不足时可补充法律常识但须注明「此部分为法律常识补充，非该合约原文」。3) 以表格或条列呈现条款对比。4) 引用处标注 [编号]，文末列出 (source#chunk)。"""

# 多查询检索：产生辅助问句以补足交叉比对脉络（如管辖法院 + 双方地址）
_AUX_QUERIES_SYSTEM = """你是合约检索辅助专家。根据「主问句」产出 1～3 个简短的「辅助检索问句」，用来从知识库补足交叉比对所需的脉络。例如：主问句为「管辖法院」时，辅助问句可含「双方公司登记地址」「立约人地址」；主问句为「智财权归属」时，可含「付款条件」「原始码交付」。只输出 JSON 阵列，例如 ["双方登记地址", "付款条件"]，不要其他说明。"""


def _match_key(m: dict[str, Any]) -> tuple[str, int | None]:
    """用于合并多查询结果时的去重键：(source, chunk_index) 或 (id, 0)。"""
    meta = m.get("metadata") or {}
    sid = m.get("id")
    if sid:
        return (str(sid), 0)
    return (str(meta.get("source", "")), meta.get("chunk_index"))


def _generate_auxiliary_queries(
    chat_client: Any,
    llm_model: str,
    main_query: str,
    max_queries: int = 3,
) -> list[str]:
    """依主问句产出 1～max 个辅助检索问句，供多查询检索合并脉络。失败或空则回传空列表。"""
    if not (main_query or "").strip():
        return []
    prompt = f"主问句：{main_query.strip()}\n请输出辅助检索问句的 JSON 阵列："
    try:
        _bump_llm_call("rag_aux_query")
        out = chat_client.models.generate_content(
            model=llm_model,
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=_AUX_QUERIES_SYSTEM),
            **_timeout_kwargs(chat_client, "rag_aux_query"),
        )
        text = (out.text or "").strip()
        # 尝试解析 JSON 阵列
        if "[" in text:
            start, end = text.index("["), text.rindex("]") + 1
            arr = json.loads(text[start:end])
        else:
            arr = json.loads(text)
        if not isinstance(arr, list):
            return []
        queries = [str(q).strip() for q in arr if q and str(q).strip()][:max_queries]
        return queries
    except Exception as e:
        logger.warning("Auxiliary queries generation failed: %s", e, exc_info=True)
        return []


def _init_clients_and_index() -> tuple[Any, genai.Client, Any, int, str, str, str]:
    """共用的环境初始化：委派给 rag_common。回传 (chat_client, embed_client, index, dim, llm_model, embed_model, index_name)。"""
    return get_clients_and_index()


# Dedup：相同 hash 或与已保留项相似度 > 此门槛即视为重复并移除
_DEDUP_HIGH_SIMILARITY_THRESHOLD = 0.98


def _normalize_text_for_dedup(text: str) -> str:
    """将文字正规化供 dedup 比对（空白压缩、strip）。"""
    return " ".join((text or "").strip().split())


def _text_similarity(a: str, b: str) -> float:
    """两段文字相似度 [0, 1]，用于高相似度 dedup 与 MMR。"""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _get_text(m: dict[str, Any]) -> str:
    """从 match 的 metadata 取出 text。"""
    return (m.get("metadata") or {}).get("text") or ""


def _dedup_matches(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dedup：hash 值一样的直接砍掉；与已保留项相似度 > 0.98 的也砍掉。"""
    seen_hashes: set[str] = set()
    kept: list[dict[str, Any]] = []
    for m in matches:
        text = _get_text(m).strip()
        if not text:
            continue
        norm = _normalize_text_for_dedup(text)
        h = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        if h in seen_hashes:
            continue
        # 与已保留项相似度极高（>0.98）则视为重复
        too_similar = False
        for k in kept:
            sim = _text_similarity(text, _get_text(k))
            if sim >= _DEDUP_HIGH_SIMILARITY_THRESHOLD:
                too_similar = True
                break
        if too_similar:
            continue
        seen_hashes.add(h)
        kept.append(m)
    return kept


def _mmr_select(
    matches: list[dict[str, Any]],
    top_n: int = 5,
    lambda_: float = 0.6,
) -> list[dict[str, Any]]:
    """MMR：从剩余结果中选出最具代表性的 Top N。λ 权重 relevance，1-λ 权重 diversity。

    MMR(d) = λ * rel(d) - (1-λ) * max(sim(d, s) for s in selected)
    rel(d) 使用 Pinecone 的 score（先正规化到 [0,1]）；doc-doc sim 用文字相似度。
    """
    if not matches or top_n <= 0:
        return []
    top_n = min(top_n, len(matches))
    # 正规化 relevance：Pinecone 可能为 cosine，若已有 [0,1] 则不变
    scores = []
    for m in matches:
        s = m.get("score")
        if s is None:
            s = 0.0
        elif not isinstance(s, (int, float)):
            s = 0.0
        scores.append(float(s))
    min_s, max_s = min(scores), max(scores)
    if max_s > min_s:
        rel = [(s - min_s) / (max_s - min_s) for s in scores]
    else:
        rel = [1.0] * len(scores)

    selected: list[int] = []
    remaining = list(range(len(matches)))
    texts = [_get_text(matches[i]) for i in range(len(matches))]

    # 第一个选 relevance 最高
    best_idx = max(remaining, key=lambda i: rel[i])
    selected.append(best_idx)
    remaining.remove(best_idx)

    while len(selected) < top_n and remaining:
        best_mmr = -1.0
        best_i = remaining[0]
        for i in remaining:
            max_sim_to_selected = 0.0
            for j in selected:
                sim = _text_similarity(texts[i], texts[j])
                if sim > max_sim_to_selected:
                    max_sim_to_selected = sim
            mmr = lambda_ * rel[i] - (1.0 - lambda_) * max_sim_to_selected
            if mmr > best_mmr:
                best_mmr = mmr
                best_i = i
        selected.append(best_i)
        remaining.remove(best_i)

    return [matches[i] for i in selected]


def _rerank_with_llm(
    client: genai.Client,
    llm_model: str,
    question: str,
    matches: list[dict[str, Any]],
    top_n: int,
) -> list[dict[str, Any]]:
    """使用 Gemini 对检索结果做 rerank，仅保留最相关的前 top_n 笔。

    若解析失败，会回传原本的前 top_n 笔，确保不会坏掉整个流程。
    """
    if not matches or top_n <= 0:
        return []

    top_n = min(top_n, len(matches))

    # 准备候选片段摘要，避免 prompt 过长
    desc_blocks: list[str] = []
    for i, m in enumerate(matches, start=1):
        md = m.get("metadata") or {}
        text = (md.get("text") or "").strip()
        if not text:
            continue
        snippet = text[:500]
        desc_blocks.append(f"候选 {i}：\n{snippet}")

    if not desc_blocks:
        return matches[:top_n]

    system = (
        "你是一个检索结果重排器，请依照与问题的相关程度，由高到低排序候选片段。\n"
        "只需输出前 N 个编号，以逗号分隔，例如：1,3,2\n"
        "禁止输出任何解释或多余文字。"
    )

    prompt = (
        f"问题：{question}\n\n"
        f"N = {top_n}\n\n"
        "以下是多个候选片段：\n\n"
        + "\n\n".join(desc_blocks)
        + "\n\n请根据与问题的相关性，输出前 N 个候选的编号（1 开始），以逗号分隔："
    )

    _bump_llm_call("rag_rerank")
    out = client.models.generate_content(
        model=llm_model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=system),
        **_timeout_kwargs(client, "rag_rerank"),
    )
    text = (out.text or "").strip()

    # 从输出中撷取编号
    nums = re.findall(r"\d+", text)
    order: list[int] = []
    for n in nums:
        idx = int(n)
        if 1 <= idx <= len(matches) and idx not in order:
            order.append(idx)
        if len(order) >= top_n:
            break

    if not order:
        return matches[:top_n]

    # 依照模型输出的顺序重排
    return [matches[i - 1] for i in order]


def _select_rerank_method() -> str:
    """决定 rerank 方式：mmr（预设，免费且快）/ llm（品质优先，多一次 LLM 调用）/ none。

    相容行为：若只设定 `RAG_MMR_LAMBDA` 而未设定 `RAG_RERANK_METHOD`，仍使用 MMR。
    设定 `RAG_RERANK_METHOD=llm` 可明确启用 LLM rerank（付出延迟换取精度）。
    """
    method = os.getenv("RAG_RERANK_METHOD", "").strip().lower()
    if method in ("mmr", "llm", "none"):
        return method
    # legacy fallback：RAG_MMR_LAMBDA 存在 → mmr，否则预设 mmr（原本预设是 llm，已调整）
    return "mmr"


def _rerank_candidates(
    matches: list[dict[str, Any]],
    *,
    top_n: int,
    question: str,
    chat_client: genai.Client,
    rerank_model: str,
) -> list[dict[str, Any]]:
    method = _select_rerank_method()
    if method == "none":
        return matches[:top_n]
    if method == "llm":
        try:
            return _rerank_with_llm(chat_client, rerank_model, question, matches, top_n=top_n)
        except Exception as e:
            logger.warning("LLM rerank failed, fall back to MMR: %s", e)
    mmr_lambda_env = os.getenv("RAG_MMR_LAMBDA", "").strip()
    try:
        lam = float(mmr_lambda_env) if mmr_lambda_env else 0.6
        lam = max(0.0, min(1.0, lam))
    except ValueError:
        lam = 0.6
    return _mmr_select(matches, top_n=top_n, lambda_=lam)


_GRAPH = None

# Query Rewriting：依对话历史将短问／代名词问题改写成完整检索问句
_QUERY_REWRITE_SYSTEM = (
    "你是一个专注于合约法遵的检索问句重写专家。请根据提供的「对话历史」，将使用者最新的「简短或具代名词的问题（如：那延期呢？、这条的罚则是什么？）」改写成一个完整、独立且适合用于向量检索的查询语句（例如：这份合约中关于付款延期的罚则是什么？）。如果原问题已经很完整，请直接输出原问题。请只输出重写后的问句，不要加上任何解释。"
)


def _rewrite_query_for_retrieval(
    chat_client: Any,
    llm_model: str,
    question: str,
    history: list[dict[str, Any]],
) -> str:
    """依对话历史用 LLM 将目前问题改写成适合向量检索的完整问句；失败或空则回传原 question。"""
    if not (question or "").strip():
        return question or ""
    history = history[-MAX_HISTORY_TURNS:]
    history_blocks: list[str] = []
    for turn in history:
        role = turn.get("role", "user")
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        label = "使用者" if role == "user" else "助理"
        history_blocks.append(f"{label}：{content}")
    history_text = "\n".join(history_blocks)
    if not history_text.strip():
        return (question or "").strip()
    prompt = f"## 对话历史\n{history_text}\n\n## 目前问题（请改写成完整检索问句）\n{question}"
    try:
        _bump_llm_call("rag_rewrite")
        out = chat_client.models.generate_content(
            model=llm_model,
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=_QUERY_REWRITE_SYSTEM),
            **_timeout_kwargs(chat_client, "rag_rewrite"),
        )
        rewritten = (out.text or "").strip()
        return rewritten if rewritten else (question or "").strip()
    except Exception as e:
        logger.warning("Query rewrite failed, using original question: %s", e, exc_info=True)
        return (question or "").strip()


def _build_graph():
    global _GRAPH
    if _GRAPH is not None:
        return _GRAPH

    chat_client, embed_client, index, index_dim, llm_model, embed_model, index_name = _init_clients_and_index()
    rag_rewrite_model = get_model_for_stage("rag_rewrite", llm_model)
    rag_aux_query_model = get_model_for_stage("rag_aux_query", rag_rewrite_model)
    rag_rerank_model = get_model_for_stage("rag_rerank", rag_rewrite_model)
    rag_package_model = get_model_for_stage("rag_package", llm_model)
    rag_generate_model = get_model_for_stage("rag_generate", llm_model)
    logger.info(
        "rag_graph model profile: rewrite=%s aux_query=%s rerank=%s package=%s generate=%s",
        rag_rewrite_model,
        rag_aux_query_model,
        rag_rerank_model,
        rag_package_model,
        rag_generate_model,
    )

    def retrieve(state: RAGState) -> RAGState:
        t0 = time.perf_counter()
        question = state["question"]
        top_k = state.get("top_k") or int(os.getenv("TOP_K", "5"))
        history = state.get("history", [])
        strict = bool(state.get("strict", False))

        try:
            # Query Rewriting：依对话历史用 LLM 将短问／代名词改写成完整检索问句（RAG_USE_HISTORY_FOR_QUERY=1 建议开启）
            query_for_embed = question
            if os.getenv("RAG_USE_HISTORY_FOR_QUERY", "").strip().lower() in ("1", "true", "yes") and history:
                query_for_embed = _rewrite_query_for_retrieval(
                    chat_client, rag_rewrite_model, question, history
                )

            internal_top_k = max(top_k, int(os.getenv("RAG_INTERNAL_TOP_K", "20")))
            aux_top_k = int(os.getenv("RAG_AUX_QUERY_TOP_K", "8"))
            aux_max = int(os.getenv("RAG_AUX_QUERY_MAX", "3"))
            use_multi_query = os.getenv("RAG_MULTI_QUERY", "").strip().lower() in ("1", "true", "yes")
            filter_chat_id = state.get("chat_id")
            query_filter = {"chat_id": {"$eq": filter_chat_id}} if filter_chat_id else None

            qvec = _embed_query_common(
                embed_client,
                query_for_embed,
                model=embed_model,
                output_dimensionality=index_dim,
            )
            res = index.query(vector=qvec, top_k=internal_top_k, include_metadata=True, filter=query_filter)
            raw_matches = list(res.get("matches", []) or [])
            seen_keys = {_match_key(m) for m in raw_matches}

            if use_multi_query and query_for_embed.strip():
                aux_queries = _generate_auxiliary_queries(
                    chat_client, rag_aux_query_model, query_for_embed, max_queries=aux_max
                )
                aux_queries = [q for q in aux_queries if q]

                def _run_aux_query(aux_q: str) -> tuple[str, list[dict[str, Any]] | None, Exception | None]:
                    try:
                        qvec_aux = _embed_query_common(
                            embed_client,
                            aux_q,
                            model=embed_model,
                            output_dimensionality=index_dim,
                        )
                        res_aux = index.query(
                            vector=qvec_aux,
                            top_k=aux_top_k,
                            include_metadata=True,
                            filter=query_filter,
                        )
                        return aux_q, list(res_aux.get("matches", []) or []), None
                    except Exception as e:  # pragma: no cover - network errors
                        return aux_q, None, e

                if aux_queries:
                    max_workers = min(len(aux_queries), int(os.getenv("RAG_AUX_QUERY_CONCURRENCY", "4")))
                    with ThreadPoolExecutor(max_workers=max_workers) as pool:
                        futures = [pool.submit(_run_aux_query, q) for q in aux_queries]
                        for fut in as_completed(futures):
                            aux_q, matches_aux, err = fut.result()
                            if err is not None:
                                _note_degraded(state, "aux_query_failed")
                                logger.warning("Auxiliary query failed for %r: %s", aux_q, err, exc_info=True)
                                continue
                            for m in matches_aux or []:
                                k = _match_key(m)
                                if k not in seen_keys:
                                    seen_keys.add(k)
                                    raw_matches.append(m)
                merge_cap = int(os.getenv("RAG_MERGE_CAP", str(2 * internal_top_k)))
                if len(raw_matches) > merge_cap:
                    raw_matches = sorted(
                        raw_matches,
                        key=lambda x: (x.get("score") is not None, x.get("score") or 0.0),
                        reverse=True,
                    )[:merge_cap]

            # Hybrid：向量 + BM25，RRF 合并（RAG_USE_BM25=1 且语料存在时）
            did_hybrid = False
            use_bm25 = os.getenv("RAG_USE_BM25", "").strip().lower() in ("1", "true", "yes")
            if use_bm25 and raw_matches:
                corpus = load_bm25_corpus()
                if corpus:
                    bm25, _tokenized, corpus_by_id = build_bm25_index(corpus)
                    if bm25 is not None:
                        top_k_bm25 = min(int(os.getenv("RAG_BM25_TOP_K", "20")), 50)
                        bm25_pairs = bm25_search(
                            bm25, corpus, query_for_embed, top_k=top_k_bm25, filter_chat_id=filter_chat_id
                        )
                        k_rrf = int(os.getenv("RAG_RRF_K", "60"))
                        raw_matches = merge_hybrid_rrf(raw_matches, bm25_pairs, corpus_by_id, k=k_rrf)
                        did_hybrid = True

            min_score_env = os.getenv("RAG_MIN_SCORE")
            min_score = float(min_score_env) if min_score_env is not None else 0.0
            if did_hybrid:
                min_score = 0.0  # RRF 分数非 cosine，不依门槛过滤
            filtered_matches = [
                m for m in raw_matches if (s := m.get("score")) is None or s >= min_score
            ]

            if os.getenv("RAG_DEDUP_ENABLED", "").strip().lower() in ("1", "true", "yes"):
                filtered_matches = _dedup_matches(filtered_matches)

            if not filtered_matches:
                logger.info("rag_graph node=retrieve duration_sec=%.3f outcome=ok", time.perf_counter() - t0)
                return {
                    "question": question,
                    "top_k": top_k,
                    "context": "(无检索内容)",
                    "sources": [],
                    "chunks": [],
                    "answer": state.get("answer", ""),
                    "history": history,
                    "strict": strict,
                    "packaged_context": "",
                }

            rerank_top_n = min(max(top_k, 1), int(os.getenv("RAG_RERANK_TOP_N", "5")))
            best_matches = _rerank_candidates(
                filtered_matches,
                top_n=rerank_top_n,
                question=question,
                chat_client=chat_client,
                rerank_model=rag_rerank_model,
            )

            context, sources, cleaned_chunks = _format_context_common(best_matches)
            if not context:
                context = "(无检索内容)"

            logger.info("rag_graph node=retrieve duration_sec=%.3f outcome=ok", time.perf_counter() - t0)
            return {
                "question": question,
                "top_k": top_k,
                "context": context,
                "sources": sources,
                "chunks": cleaned_chunks,
                "answer": state.get("answer", ""),
                "history": history,
                "strict": strict,
                "packaged_context": "",
            }
        except Exception as e:
            logger.exception("rag_graph node=retrieve failed")
            logger.info("rag_graph node=retrieve duration_sec=%.3f outcome=error", time.perf_counter() - t0)
            return {
                "question": question,
                "top_k": top_k,
                "context": "(无检索内容)",
                "sources": [],
                "chunks": [],
                "answer": state.get("answer", ""),
                "history": history,
                "strict": strict,
                "packaged_context": "",
                "error": str(e)[:500],
            }

    def package(state: RAGState) -> RAGState:
        """调查员：用法务检索专家 Prompt 将检索内容打包成「原始条文脉络」+「知识库参考依据」，供判官使用。"""
        t0 = time.perf_counter()
        question = state["question"]
        context = state.get("context") or ""
        history = state.get("history", [])
        strict = bool(state.get("strict", False))
        if not context.strip() or context.strip() == "(无检索内容)":
            logger.info("rag_graph node=package duration_sec=%.3f outcome=skip", time.perf_counter() - t0)
            return {**state, "packaged_context": context or ""}
        history_text = _build_history_blocks(history)
        if history_text:
            prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}\n\n## 检索内容\n{context}"
        else:
            prompt = f"## 问题\n{question}\n\n## 检索内容\n{context}"
        try:
            _bump_llm_call("rag_package")
            out = chat_client.models.generate_content(
                model=rag_package_model,
                contents=prompt,
                config=types.GenerateContentConfig(system_instruction=_INVESTIGATOR_SYSTEM),
                **_timeout_kwargs(chat_client, "rag_package"),
            )
            packaged_context = (out.text or "").strip() or context
        except LLMBudgetExceeded:
            _note_degraded(state, "package_budget_exceeded")
            logger.warning("Investigator package skipped: LLM budget exhausted", exc_info=False)
            packaged_context = context
        except Exception as e:
            _note_degraded(state, "package_failed")
            logger.warning("Investigator package failed, pass through context: %s", e, exc_info=True)
            packaged_context = context
        logger.info("rag_graph node=package duration_sec=%.3f outcome=ok", time.perf_counter() - t0)
        return {
            "question": question,
            "top_k": state.get("top_k", int(os.getenv("TOP_K", "5"))),
            "context": context,
            "sources": state.get("sources", []),
            "chunks": state.get("chunks", []),
            "answer": state.get("answer", ""),
            "history": history,
            "strict": strict,
            "packaged_context": packaged_context,
        }

    def generate(state: RAGState) -> RAGState:
        """判官：仅依调查员提供的 packaged_context 做风险判定。检索失败（state 含 error）时直接回复错误讯息不呼叫 LLM。"""
        t0 = time.perf_counter()
        question = state["question"]
        context = state.get("context") or ""
        packaged_context = state.get("packaged_context") or context
        history = state.get("history", [])
        strict = bool(state.get("strict", False))
        err = state.get("error")

        if err:
            answer = (
                "检索时发生错误，无法依知识库回答。请稍后再试或检查向量库连线。\n"
                "（错误摘要：" + (err[:300] + "…" if len(err) > 300 else err) + "）"
            )
            logger.info("rag_graph node=generate duration_sec=%.3f outcome=error_reply", time.perf_counter() - t0)
            return {
                "question": question,
                "top_k": state.get("top_k", int(os.getenv("TOP_K", "5"))),
                "context": context,
                "sources": state.get("sources", []),
                "chunks": state.get("chunks", []),
                "answer": answer,
                "history": history,
                "strict": strict,
                "packaged_context": packaged_context,
            }

        history_text = _build_history_blocks(history)
        system = _JUDGE_SYSTEM_STRICT if strict else _JUDGE_SYSTEM_ADVISOR
        if history_text:
            prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}\n\n## 检索专家提供的脉络（原始条文脉络与知识库参考依据）\n{packaged_context}"
        else:
            prompt = f"## 问题\n{question}\n\n## 检索专家提供的脉络（原始条文脉络与知识库参考依据）\n{packaged_context}"

        try:
            _bump_llm_call("rag_generate")
        except LLMBudgetExceeded:
            _note_degraded(state, "generate_budget_exceeded")
            logger.warning("Generate skipped: LLM budget exhausted; returning degraded answer")
            answer = (
                "本次检索呼叫次数已达上限，为避免失控成本已提早结束。\n"
                "请稍后再试，或将 `RAG_MAX_LLM_CALLS` 调高后重试。"
            )
            return {
                "question": question,
                "top_k": state.get("top_k", int(os.getenv("TOP_K", "5"))),
                "context": context,
                "sources": state.get("sources", []),
                "chunks": state.get("chunks", []),
                "answer": answer,
                "history": history,
                "strict": strict,
                "packaged_context": packaged_context,
            }
        out = chat_client.models.generate_content(
            model=rag_generate_model,
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=system),
            **_timeout_kwargs(chat_client, "rag_generate"),
        )
        answer = (out.text or "").strip()
        logger.info("rag_graph node=generate duration_sec=%.3f outcome=ok", time.perf_counter() - t0)
        return {
            "question": question,
            "top_k": state.get("top_k", int(os.getenv("TOP_K", "5"))),
            "context": context,
            "sources": state.get("sources", []),
            "chunks": state.get("chunks", []),
            "answer": answer,
            "history": history,
            "strict": strict,
            "packaged_context": packaged_context,
        }

    def _route_after_retrieve(s: RAGState) -> str:
        """无检索内容时跳过调查员（package），直接进判官（generate），省一次 LLM 呼叫。"""
        ctx = (s.get("context") or "").strip()
        if not ctx or ctx == "(无检索内容)":
            return "generate"
        return "package"

    builder = StateGraph(RAGState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("package", package)
    builder.add_node("generate", generate)
    builder.set_entry_point("retrieve")
    builder.add_conditional_edges("retrieve", _route_after_retrieve, {"package": "package", "generate": "generate"})
    builder.add_edge("package", "generate")
    builder.add_edge("generate", END)

    _GRAPH = builder.compile(checkpointer=MemorySaver())
    return _GRAPH


def run_rag(
    question: str,
    top_k: int | None = None,
    history: list[dict[str, Any]] | None = None,
    strict: bool = False,
    chat_id: str | None = None,
) -> RAGState:
    """对外公开：使用 LangGraph 跑一次 RAG 流程。

    history：前文对话纪录（role/user, content）
    strict：是否严格只依据检索内容与历史回答
    chat_id：若设定，检索仅限此对话上传的 chunks；亦用于 Checkpointing 的 thread_id（同一对话可沿用同一 id 以支援未来重放／续跑）。
    """
    graph = _build_graph()
    _reset_llm_budget(_get_max_llm_calls())
    state: dict[str, Any] = {
        "question": question,
        "top_k": top_k or int(os.getenv("TOP_K", "5")),
        "context": "",
        "sources": [],
        "chunks": [],
        "answer": "",
        "history": list(history or []),
        "strict": strict,
        "packaged_context": "",
        "llm_calls": 0,
        "degraded_steps": [],
    }
    if chat_id:
        state["chat_id"] = chat_id
    # 没带 chat_id 时使用随机 uuid 作为 thread_id，避免所有匿名请求共用 "default" thread 造成跨请求污染。
    thread_id = chat_id if chat_id else f"anon-{uuid.uuid4().hex}"
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    result_raw = graph.invoke(cast(RAGState, state), config=config)
    result: RAGState = {
        "question": result_raw.get("question", question),
        "top_k": result_raw.get("top_k", state["top_k"]),
        "context": result_raw.get("context", ""),
        "sources": result_raw.get("sources", []),
        "chunks": result_raw.get("chunks", []),
        "answer": result_raw.get("answer", ""),
        "history": result_raw.get("history", state["history"]),
        "strict": bool(result_raw.get("strict", state["strict"])),
        "packaged_context": result_raw.get("packaged_context", ""),
        "llm_calls": _get_llm_calls(),
        "degraded_steps": list(result_raw.get("degraded_steps") or []),
    }
    if result_raw.get("error"):
        result["error"] = result_raw["error"]
    return result


def retrieve_only(
    question: str,
    top_k: int = 5,
    chat_id: str | None = None,
) -> tuple[str, list[str], list[dict[str, Any]], float | None]:
    """仅做检索、不生成。与主 RAG 共用同一套流程：多取 internal_top_k → 过滤 → 可选 dedup → LLM rerank。

    供 Research Agent 判断是否要补网搜；回传 (context, sources, chunks, top_score)。无结果时 top_score 为 None。
    chat_id：若设定，只检索该对话上传的 chunks。
    """
    chat_client, embed_client, index, index_dim, llm_model, embed_model, _index_name = _init_clients_and_index()
    rag_rerank_model = get_model_for_stage("rag_rerank", llm_model)
    qvec = _embed_query_common(
        embed_client,
        question,
        model=embed_model,
        output_dimensionality=index_dim,
    )
    query_filter = {"chat_id": {"$eq": chat_id}} if chat_id else None
    internal_top_k = max(top_k, int(os.getenv("RAG_INTERNAL_TOP_K", "20")))
    res = index.query(
        vector=qvec,
        top_k=internal_top_k,
        include_metadata=True,
        filter=query_filter,
    )
    raw_matches = res.get("matches", []) or []
    if not raw_matches:
        return "(无检索内容)", [], [], None

    did_hybrid = False
    if os.getenv("RAG_USE_BM25", "").strip().lower() in ("1", "true", "yes"):
        corpus = load_bm25_corpus()
        if corpus:
            bm25, _tok, corpus_by_id = build_bm25_index(corpus)
            if bm25 is not None:
                top_k_bm25 = min(int(os.getenv("RAG_BM25_TOP_K", "20")), 50)
                bm25_pairs = bm25_search(bm25, corpus, question, top_k=top_k_bm25, filter_chat_id=chat_id)
                k_rrf = int(os.getenv("RAG_RRF_K", "60"))
                raw_matches = merge_hybrid_rrf(raw_matches, bm25_pairs, corpus_by_id, k=k_rrf)
                did_hybrid = True

    min_score_env = os.getenv("RAG_MIN_SCORE")
    min_score = 0.0 if did_hybrid else (float(min_score_env) if min_score_env is not None else 0.0)
    filtered_matches: list[dict[str, Any]] = []
    for m in raw_matches:
        score = m.get("score")
        if score is None or score >= min_score:
            filtered_matches.append(m)
    if not filtered_matches:
        return "(无检索内容)", [], [], None

    top_score = filtered_matches[0].get("score")
    if top_score is not None and not isinstance(top_score, (int, float)):
        top_score = None

    if os.getenv("RAG_DEDUP_ENABLED", "").strip().lower() in ("1", "true", "yes"):
        filtered_matches = _dedup_matches(filtered_matches)
    if not filtered_matches:
        return "(无检索内容)", [], [], top_score

    rerank_top_n = min(max(top_k, 1), int(os.getenv("RAG_RERANK_TOP_N", "5")))
    best_matches = _rerank_candidates(
        filtered_matches,
        top_n=rerank_top_n,
        question=question,
        chat_client=chat_client,
        rerank_model=rag_rerank_model,
    )
    context, sources, cleaned = _format_context_common(best_matches)
    return context, sources, cleaned, top_score


def search_similar(
    query_text: str,
    top_k: int = 10,
) -> tuple[list[str], list[dict[str, Any]]]:
    """语意搜寻：依使用者提供的文字找出知识库中最相关的段落。

    不回传生成答案，只回传 (sources, chunks) 供呼叫端组装成回答。
    """
    chat_client, embed_client, index, index_dim, _llm_model, embed_model, _index_name = _init_clients_and_index()
    qvec = _embed_query_common(
        embed_client,
        query_text,
        model=embed_model,
        output_dimensionality=index_dim,
    )
    res = index.query(vector=qvec, top_k=top_k, include_metadata=True)
    matches = res.get("matches", []) or []
    _context, sources, cleaned = _format_context_common(matches)
    return sources, cleaned


def summarize_source(
    source: str,
    max_chunks: int = 50,
) -> str:
    """对单一来源（某份文件）做摘要：依 source 过滤取回 chunks，组文后用 LLM 总结。"""
    if not (source or source.strip()):
        return "未指定来源（source 为空）。"
    source = source.strip()
    chat_client, embed_client, index, index_dim, llm_model, embed_model, _index_name = _init_clients_and_index()
    rag_summary_model = get_model_for_stage("rag_summary", llm_model)
    # 用 source 名称当查询向量，搭配 metadata filter 只取该来源的 chunks
    qvec = _embed_query_common(
        embed_client,
        source,
        model=embed_model,
        output_dimensionality=index_dim,
    )
    try:
        res = index.query(
            vector=qvec,
            top_k=max_chunks,
            include_metadata=True,
            filter={"source": {"$eq": source}},
        )
    except Exception as e:
        logger.warning("summarize_source query failed for source=%r: %s", source, e, exc_info=True)
        return f"查询该来源时发生错误：{e!s}"
    matches = res.get("matches", []) or []
    if not matches:
        return f"知识库中找不到来源「{source}」，或该来源尚无内容。"
    # 依 chunk_index 排序后组文
    with_index = [(m.get("metadata") or {}, m) for m in matches]
    with_index.sort(key=lambda x: x[0].get("chunk_index", 0))
    parts: list[str] = []
    for md, _m in with_index:
        text = (md.get("text") or "").strip()
        if text:
            parts.append(text)
    full_text = "\n\n".join(parts)
    if not full_text:
        return f"来源「{source}」的内容为空，无法摘要。"
    # 避免超过模型 context 上限，只取前一段
    max_chars = int(os.getenv("RAG_SUMMARY_MAX_CHARS", "80000"))
    if len(full_text) > max_chars:
        full_text = full_text[:max_chars] + "\n\n[... 后略 ...]"
    system = (
        "你是一个文件摘要助理。请根据以下「单一来源」的完整内容，撰写一份简洁摘要。\n"
        "摘要应涵盖：主旨、关键数字或事实、重要结论或风险（若有）。使用条列或短段即可。"
    )
    prompt = f"## 来源\n{source}\n\n## 内容\n{full_text}\n\n请产出上述来源的摘要："
    out = chat_client.models.generate_content(
        model=rag_summary_model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=system),
        **_timeout_kwargs(chat_client, "rag_summary"),
    )
    return (out.text or "").strip() or "无法产生摘要。"


if __name__ == "__main__":
    q = input("请输入问题：").strip()
    if not q:
        raise SystemExit(0)
    out = run_rag(q)
    print("=== 回答 ===\n")
    print(out.get("answer", ""))

