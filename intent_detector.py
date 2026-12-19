"""意图侦测（规则优先）：从使用者问题判断是否需走特定 tool 路径。

从 `agent_router.py` 抽出，降低该档负担并方便独立测试。
仅包含纯规则（re/str 比对），不呼叫 LLM；LLM gate（`firecrawl_intent_with_llm`）
仍留在 agent_router.py。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Tuple


def _extract_url_from_text(text: str) -> str | None:
    """从文字中撷取第一个 http(s) URL。"""
    if not text or not text.strip():
        return None
    m = re.search(r"https?://[^\s<>)\]]+", text.strip())
    return m.group(0).rstrip(".,;:)") if m else None


# ---------- Firecrawl 意图 ----------
_FIRECRAWL_SCRAPE_PHRASES = (
    "爬这个网页", "撷取这个网页", "抓这个网页", "抓取网页",
    "撷取此 url", "撷取此 url", "撷取这个 url", "爬这个 url",
    "帮我爬", "帮我撷取", "把这页", "这则连结", "这个连结",
)
_FIRECRAWL_SEARCH_PHRASES = (
    "搜寻并撷取", "撷取网路", "从网路搜寻并撷取",
    "搜寻网路并撷取", "网路搜寻并撷取", "找.*新闻", "网路上的.*新闻",
)


def firecrawl_intent(question: str) -> Tuple[str, Dict[str, Any]] | None:
    """判断是否应使用 Firecrawl 以及用哪一个 tool（scrape_url / firecrawl_search）。"""
    if not question or not question.strip():
        return None
    q = question.strip()
    url = _extract_url_from_text(q)

    if url:
        for phrase in _FIRECRAWL_SCRAPE_PHRASES:
            if phrase in q or phrase.replace("网页", "连结") in q:
                return ("scrape_url", {"url": url, "only_main_content": True})
        if "撷取" in q or "爬" in q or "抓" in q:
            return ("scrape_url", {"url": url, "only_main_content": True})

    for phrase in _FIRECRAWL_SEARCH_PHRASES:
        if re.search(phrase, q):
            query = q
            for p in ("搜寻并撷取", "撷取网路", "从网路搜寻并撷取", "搜寻网路并撷取", "网路搜寻并撷取"):
                query = query.replace(p, "").strip()
            if re.match(r"^找.*新闻$", q):
                query = re.sub(r"^找\s*", "", q).strip()
            if query:
                return ("firecrawl_search", {"query": query, "limit": 5})
            break

    if re.search(r"(台湾|全球|最新).*新闻", q) or "网路上的" in q or "网路上找" in q:
        return ("firecrawl_search", {"query": q, "limit": 5})

    return None


# ---------- 台湾法律／司法院检索意图 ----------
_TW_LAW_PHRASES = (
    "司法院法学资料检索",
    "法学资料检索系统",
    "lawsearch.judicial",
    "judicial.gov.tw",
    "搜寻司法院",
    "去搜寻司法院",
    "查司法院",
    "查询.*法律条",
    "查法律条文",
    "查.*法第.*条",
    "根据文件.*条例",
    "根据文件.*法条",
)


def tw_law_intent(question: str) -> Tuple[str, Dict[str, Any]] | None:
    """使用者明确要查司法院／法律条文时，强制走 tw_law_web_search。"""
    if not question or not question.strip():
        return None
    q = question.strip()
    for phrase in _TW_LAW_PHRASES:
        if re.search(phrase, q):
            return ("tw_law_web_search", {"query": q})
    return None


def contract_risk_with_law_intent(question: str) -> Tuple[str, Dict[str, Any]] | None:
    """使用者明确要求「查法条／法律／司法院」时，走合约＋法条查询流程。"""
    if not question or not question.strip():
        return None
    q = question.strip()
    contract_terms = ("合约", "契约", "契约书", "租赁契约", "采购", "标案")
    law_terms = ("法条", "法律", "条文", "民法", "消保法", "消费者保护法", "政府采购法", "条例", "司法院")
    law_action_terms = ("查", "查询", "依据", "引用", "比对", "对照")
    if any(term in q for term in contract_terms) and any(term in q for term in law_terms):
        return ("contract_risk_with_law_search", {})
    if any(term in q for term in contract_terms) and "法规" in q and any(term in q for term in law_action_terms):
        return ("contract_risk_with_law_search", {})
    return None


def contract_risk_agent_intent(question: str) -> Tuple[str, Dict[str, Any]] | None:
    """合约／采购审阅类问句，一律走含法条查询流程以自动附上司法院连结。"""
    if not question or not question.strip():
        return None
    q = question.strip()
    contract_terms = ("合约", "契约", "契约书", "采购", "租赁契约", "租赁", "标案")
    action_terms = ("审阅", "分析", "检查", "评估", "看看", "帮我看", "条款", "有什么", "有哪些", "风险", "不利")
    if any(t in q for t in contract_terms) and any(k in q for k in action_terms):
        return ("contract_risk_with_law_search", {})
    return None
