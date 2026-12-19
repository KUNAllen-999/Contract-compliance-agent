import json
import logging
import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

logger = logging.getLogger(__name__)
from google import genai
from google.genai import types

from company_tools import financial_metrics, generate_quarterly_plan, parse_dates_from_text
from echarts_mcp_client import call_echarts_mcp, use_echarts_mcp
from expert_agents import (
    CONTRACT_RISK_STRICT_SYSTEM,
    contract_risk_agent,
    data_analyst_agent,
    esg_agent,
    financial_report_agent,
)
from echarts_tools import create_chart_option
from contract_risk_parser import parse_risk_cards
from firecrawl_tools import scrape_url, search_and_scrape
from intent_detector import (
    _extract_url_from_text,
    contract_risk_agent_intent,
    contract_risk_with_law_intent,
    firecrawl_intent,
    tw_law_intent,
)
from llm_client import get_model_for_stage, get_timeout_for_stage
from progress import emit_progress
from rag_graph import retrieve_only, run_rag, search_similar, summarize_source
from sources_registry import list_sources

# ---------- Tool 注册：支援的 tool 名称集中管理，_decide_tool 与执行分支皆依此为准 ----------
SUPPORTED_TOOLS = frozenset({
    "rag_search",
    "research",
    "small_talk",
    "list_sources",
    "search_similar",
    "summarize_source",
    "web_search",
    "scrape_url",
    "firecrawl_search",
    "ask_web_vs_rag",
    "create_chart",
    "analyze_and_chart",
    "financial_metrics",
    "parse_dates_from_text",
    "generate_quarterly_plan",
    "financial_report_agent",
    "esg_agent",
    "data_analyst_agent",
    "contract_risk_agent",
    "tw_law_web_search",
    "contract_risk_with_law_search",
})


def _timeout_kwargs(client: Any, stage: str) -> dict[str, Any]:
    timeout_sec = get_timeout_for_stage(stage)
    if not timeout_sec:
        return {}
    if getattr(client, "_supports_request_timeout", False):
        return {"request_timeout_sec": timeout_sec}
    return {}


def firecrawl_intent_with_llm(question: str) -> Tuple[str, Dict[str, Any]] | None:
    """当规则无法判断时，用一次 LLM 只回答「要不要用 Firecrawl、用哪个、参数」。
    需设 FIRECRAWL_USE_LLM_GATE=1 才会被呼叫。回传 (tool_name, tool_args) 或 None。
    """
    if os.getenv("FIRECRAWL_USE_LLM_GATE", "").strip().lower() not in ("1", "true", "yes"):
        return None
    client, model = _init_llm_client()
    router_model = get_model_for_stage("router", model)
    url = _extract_url_from_text(question)
    system = (
        "你只负责判断：使用者是否要「撷取网页内容」或「搜寻网路并撷取内容」？\n"
        "若「是」且问题中有明确 URL，回传 JSON：{\"use\": \"scrape_url\", \"url\": \"该 URL\"}\n"
        "若「是」且是关键字/主题（例如新闻、某主题），回传 JSON：{\"use\": \"firecrawl_search\", \"query\": \"关键字或主题\"}\n"
        "若「否」（例如只是问知识库、一般聊天），回传：{\"use\": \"none\"}\n"
        "禁止输出其他文字，只输出一段 JSON。"
    )
    prompt = f"使用者说：{question}\n\n请输出上述 JSON："
    try:
        out = client.models.generate_content(
            model=router_model,
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=system),
            **_timeout_kwargs(client, "router"),
        )
        text = (out.text or "").strip()
        data = json.loads(text)
        use = (data.get("use") or "").strip().lower()
        if use == "scrape_url":
            u = (data.get("url") or url or "").strip()
            if u:
                return ("scrape_url", {"url": u, "only_main_content": True})
        if use == "firecrawl_search":
            query = (data.get("query") or question).strip()
            if query:
                return ("firecrawl_search", {"query": query, "limit": 5})
    except Exception as e:
        logger.debug("firecrawl_llm_gate failed: %s", e, exc_info=True)
    return None


def _format_firecrawl_scrape_result(raw: Any, max_chars: int = 30000) -> str:
    """将 Firecrawl scrape 回传值转成可显示的字串（优先 markdown）。"""
    if isinstance(raw, str):
        return raw[:max_chars] + ("…" if len(raw) > max_chars else "")
    if isinstance(raw, dict):
        md = raw.get("markdown") or raw.get("content") or raw.get("data", {}).get("markdown")
        if isinstance(md, str) and md.strip():
            return md[:max_chars] + ("…" if len(md) > max_chars else "")
        title = raw.get("metadata", {}).get("title") if isinstance(raw.get("metadata"), dict) else None
        if title:
            return f"# {title}\n\n(内容未撷取到 markdown，请检查 API 回传)"
    return str(raw)[:max_chars] + ("…" if len(str(raw)) > max_chars else "")


# ---------- 合约审阅＋法条查询流程：从合约抽出法条字号 → 查司法院／爬虫对比 → 整合评估 ----------
_CONTRACT_DISCLAIMER = (
    "本分析仅供内部风险初步检视与参考，不能视为正式法律意见，重要合约仍应由执业律师审阅。"
)
# 合约／法律审阅场景常见之法规（扩展覆盖率，避免 router 静默漏抽）。
# 条号支援 "第 N 条"、"第 N-M 条"（如劳基法 84-1）、选填 "第 N 项 第 N 款"。
_LAW_NAME_ALTERNATION = (
    r"民法"
    r"|消费者保护法|消保法"
    r"|政府采购法|政采法"
    r"|行政程序法|民事诉讼法|刑事诉讼法|行政诉讼法"
    r"|消防法|自来水法"
    r"|租赁住宅市场发展及管理条例"
    # 合约常涉：劳动、公司、智财、个资、证交、不动产、税务
    r"|劳动基准法|劳基法|劳动契约法|劳工退休金条例|性别工作平等法|职业安全卫生法"
    r"|公司法|企业并购法|证券交易法|证交法|公平交易法|公平法"
    r"|着作权法|专利法|商标法|营业秘密法"
    r"|个人资料保护法|个资法"
    r"|土地法|不动产经纪业管理条例|平均地权条例|都市计画法|建筑法|土地徵收条例"
    r"|加值型及非加值型营业税法|所得税法|遗产及赠与税法"
    r"|政府资讯公开法|电子签章法|消费者债务清理条例"
)
_LAW_REF_PATTERN = re.compile(
    rf"({_LAW_NAME_ALTERNATION})"
    r"\s*第\s*(\d+(?:[-−–]\d+)?)\s*条"
    r"(?:\s*第\s*\d+\s*项)?(?:\s*第\s*\d+\s*款)?"
)


def _extract_law_refs_from_text(text: str) -> List[str]:
    """从合约或检索内容中抽出「法律名称＋条号」，去重后回传，用于后续查司法院。"""
    if not text or not text.strip():
        return []
    seen: set[str] = set()
    out: List[str] = []
    for m in _LAW_REF_PATTERN.finditer(text):
        name = (m.group(1) or "").strip()
        num = (m.group(2) or "").strip()
        if not name or not num:
            continue
        key = f"{name}第{num}条"
        if key in seen:
            continue
        seen.add(key)
        out.append(f"{name}第{num}条")
    return out[:4]  # 最多查 4 条，控制延迟


def _web_search_with_urls(query: str, max_results: int = 5) -> Tuple[str, List[str]]:
    """呼叫 _web_search 并从回传的 markdown 中撷取 URL 列表，回传 (回答文字, URL 列表)。"""
    text = _web_search(query=query, max_results=max_results)
    urls = re.findall(r"\]\((https?://[^\)]+)\)", text)
    return text, list(dict.fromkeys(urls))  # 保持顺序去重


def _crawl_law_for_comparison(law_refs: List[str], *, max_refs: int = 5) -> Tuple[str, List[str]]:
    """使用 Firecrawl 搜寻并撷取法条相关页面，供与合约引用对比、增加可信度。回传 (markdown 摘要, URL 列表)。"""
    urls: List[str] = []
    parts: List[str] = []
    for ref in law_refs[:max_refs]:
        query = f"{ref} 全国法规资料库 OR 司法院"
        raw = search_and_scrape(query, limit=2)
        if isinstance(raw, str) and ("未设定" in raw or "失败" in raw):
            continue
        if isinstance(raw, dict):
            data = raw.get("data") if isinstance(raw.get("data"), list) else raw.get("results")
            if data:
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    meta = item.get("metadata") or {}
                    title = item.get("title") or meta.get("title") or ref
                    url_h = item.get("url") or meta.get("source") or ""
                    md = item.get("markdown") or item.get("content") or ""
                    if url_h:
                        urls.append(url_h)
                    excerpt = (md[:2500] + "…") if len(str(md)) > 2500 else (md or "")
                    if excerpt:
                        parts.append(f"### {ref}\n**来源：** {title}\n{url_h}\n\n{excerpt}")
    if not parts:
        return "", urls
    return "\n\n".join(parts), list(dict.fromkeys(urls))


def _contract_risk_with_law_search_impl(
    question: str,
    top_k: int,
    history: List[Dict[str, Any]] | None,
    chat_id: str | None = None,
    active_source: str | None = None,
) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """
    流程：1) RAG 取合约 2) 抽出法条字号 3) 逐条查司法院 4) 合并 context 后由 LLM 做风险评估。
    回传 (answer, sources, chunks)。sources 含合约 chunk 标签＋外部 URL。chat_id 若设定则仅检索该对话上传的 chunks。
    """
    emit_progress("contract_retrieve", "正在检索合约内容…")

    # RAG 语意检索：top-k chunks，与流程图 retrieve_only → RG 一致
    # top_k 拉高至 25 让合约各条款有较完整的覆盖，降低条文对应错误机率
    context_rag, sources_rag, chunks_rag, _ = retrieve_only(
        question=question, top_k=max(top_k, 25), chat_id=chat_id
    )

    # 将 chunks 按 chunk_index 升幂重排，确保 LLM 看到的条款顺序与原文一致
    # （retrieve_only 依相关性分数排序，未重排则高分 chunk 先出现，条款顺序错乱）
    _ARTICLE_LABEL_RE = re.compile(
        r"^(第[一二三四五六七八九十百千万\d]+条(?:（续）)?(?:[　 \t]*[^\n]{0,30})?)"
    )

    def _chunk_section_label(chunk: Dict[str, Any]) -> str:
        """从 chunk 文字第一行提取条款标题作为区段标签。
        若第一行符合「第X条」格式，回传「第X条 标题」；否则回传原始 tag。"""
        text = chunk.get("text", "").strip()
        first_line = text.split("\n")[0].strip() if text else ""
        m = _ARTICLE_LABEL_RE.match(first_line)
        if m:
            return m.group(1).strip()
        return chunk.get("tag", chunk.get("source", ""))

    if chunks_rag:
        chunks_rag = sorted(chunks_rag, key=lambda c: int(c.get("chunk_index", 0)))
        context_parts: List[str] = []
        for c in chunks_rag:
            text = c.get("text", "").strip()
            if not text:
                continue
            label = _chunk_section_label(c)
            context_parts.append(f"[{label}]\n{text}")
        context_rag = "\n\n".join(context_parts)

    if not context_rag or context_rag.strip() == "(无检索内容)" or not chunks_rag:
        return (
            "目前知识库中没有与合约相关的内容。请先上传并灌入合约／采购文件，再使用「合约审阅（含法条查询）」功能。",
            [],
            [],
        )

    law_sections: List[str] = []
    web_urls: List[str] = []

    # 法条外部搜寻：预设开启，有 8 秒 timeout 保护；设 LAW_SEARCH_ENABLED=0 可关闭
    law_search_enabled = os.getenv("LAW_SEARCH_ENABLED", "1").strip().lower() not in ("0", "false", "no")
    if law_search_enabled:
        law_refs = _extract_law_refs_from_text(context_rag)

        def _search_one(ref: str) -> Tuple[str, str, List[str]]:
            q = f"{ref} site:judicial.gov.tw"
            block, urls = _web_search_with_urls(q, max_results=3)
            return ref, block, urls

        queries_to_run: List[str] = list(law_refs) if law_refs else [
            "企业IT采购合约 民法承揽 验收 违约责任 site:judicial.gov.tw"
        ]
        if law_refs:
            emit_progress("law_search", f"撷取到 {len(law_refs)} 笔法条引用，并行搜寻司法院…")
        else:
            emit_progress("law_search", "合约未明示法条，依问题推导相关法规搜寻…")

        _LAW_SEARCH_TIMEOUT = int(os.getenv("LAW_SEARCH_TIMEOUT_SEC", "8"))
        with ThreadPoolExecutor(max_workers=min(len(queries_to_run), 4)) as pool:
            futures = {pool.submit(_search_one, q): q for q in queries_to_run}
            try:
                for fut in as_completed(futures, timeout=_LAW_SEARCH_TIMEOUT):
                    try:
                        ref, block, urls = fut.result()
                        if block and "无法使用网路搜寻" not in block:
                            label = ref if ref in (law_refs or []) else "相关法规与实务"
                            law_sections.append(f"### {label}\n{block}")
                            web_urls.extend(urls)
                    except Exception as exc:
                        logger.warning("law search failed: %s", exc)
            except Exception:
                logger.warning("law search timed out after %ds, skipping", _LAW_SEARCH_TIMEOUT)
    else:
        emit_progress("law_search", "依合约条文进行法务风险评估…")

    crawl_law_text = ""  # Firecrawl 爬虫已停用（速度考量）

    combined_context = "## 合约检索内容（知识库）\n\n" + context_rag
    if law_sections:
        combined_context += "\n\n## 查询到的相关条文与实务见解（司法院／网路）\n\n" + "\n\n".join(law_sections)
    else:
        combined_context += "\n\n## 查询到的相关条文\n（未找到对应条文，仅依合约内容评估。）"
    if web_urls:
        combined_context += "\n\n## 本次查询使用之外部连结（请在回答的「来源列表」中一并列出）\n" + "\n".join(f"- {u}" for u in web_urls)

    # 使用与 contract_risk_agent 相同的结构化输出格式（第X条 / 【风险等级】/ 【法务实务推演】/ 【修改建议】）
    # 并补充法条查询结果指引，确保 Risk Cards 解析器能正常运作
    system = (
        CONTRACT_RISK_STRICT_SYSTEM
        + "\n\n# 法条查询补充\n"
        "Context 中包含「查询到的相关条文与实务见解」区块（来自司法院网路搜寻）。\n"
        "请在相关条款的【法务实务推演】与【修改建议】中，引用或参考这些外部法条资料以增加可信度，"
        "并直接在文中写出完整法条名称（如民法第188条），系统将自动产生连结。\n"
        "回答中不需重复写免责声明，系统会自动于文末附加。"
    )
    history_text = ""
    if history:
        blocks = []
        for t in history[-4:]:
            role = t.get("role", "user")
            content = (t.get("content") or "").strip()
            if not content:
                continue
            label = "使用者" if role == "user" else "助理"
            blocks.append(f"{label}：{content}")
        history_text = "\n".join(blocks)

    if history_text:
        prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}\n\n{combined_context}\n\n请依上述指示产出风险评估："
    else:
        prompt = f"## 问题\n{question}\n\n{combined_context}\n\n请依上述指示产出风险评估："

    emit_progress("contract_generate", "正在产出条款风险评估…")
    client, model = _init_llm_client()
    contract_generate_model = get_model_for_stage("contract_risk_generate", model)
    out = client.models.generate_content(
        model=contract_generate_model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=system),
        **_timeout_kwargs(client, "contract_risk_generate"),
    )
    answer = (out.text or "").strip()

    # 文末一律附加免责声明，确保可见且不被遗漏
    if _CONTRACT_DISCLAIMER not in answer:
        answer += "\n\n---\n\n**【免责声明】**\n\n" + _CONTRACT_DISCLAIMER

    sources = list(sources_rag) + web_urls
    return answer, sources, chunks_rag


def _web_search(query: str, max_results: int = 8) -> str:
    """使用 Tavily 做网路搜寻；若未设定 TAVILY_API_KEY 则回传提示讯息。"""
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        return (
            "目前未设定 TAVILY_API_KEY，无法使用网路搜寻。\n"
            "请在 .env 加入 TAVILY_API_KEY（可至 https://tavily.com 申请），即可启用 web_search 工具。"
        )
    try:
        from tavily import TavilyClient

        client = TavilyClient(api_key=api_key)
        response = client.search(
            query=query,
            max_results=max_results,
            include_answer=True,
            search_depth="basic",
        )
        answer = (response.get("answer") or "").strip()
        results = response.get("results") or []
        if not answer and not results:
            return "未找到与此查询相关的网路结果。"
        lines = [answer] if answer else []
        if results:
            lines.append("\n**参考连结：**")
            for r in results:
                title = r.get("title") or "（无标题）"
                url = r.get("url") or ""
                content = (r.get("content") or "").strip()
                if content and len(content) > 200:
                    content = content[:200] + "…"
                if url:
                    lines.append(f"- [{title}]({url})")
                if content:
                    lines.append(f"  {content}")
        return "\n\n".join(lines)
    except Exception as e:
        return f"网路搜寻时发生错误：{e!s}"


def _init_llm_client() -> Tuple[Any, str]:
    """初始化 chat 用 LLM client（可为 Gemini 或 Groq，由 EVAL_USE_GROQ + GROQ_API_KEY 决定）。"""
    from llm_client import get_chat_client_and_model

    return get_chat_client_and_model()


def _analyze_and_chart(
    client: genai.Client,
    model: str,
    question: str,
    top_k: int = 8,
    generate_chart: bool = True,
    chat_id: str | None = None,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """从知识库检索财报/文件内容，用 LLM 分析可视化项目；若 generate_chart=True 再产出一张图。
    回传 (answer_text, chart_option/asked_chart_confirmation 或 None)。"""
    context, sources, chunks, _ = retrieve_only(question=question, top_k=top_k, chat_id=chat_id)
    analysis_model = get_model_for_stage("analysis", model)
    if not context or context.strip() == "(无检索内容)" or not chunks:
        return "知识库中找不到与「财报」或「资料」相关的内容，请先灌入文件（例如 data 里的财报）或改用 list_sources 查看有哪些来源。", None

    system = (
        "你是一位财务分析助理。请根据「检索内容」与「使用者问题」做两件事：\n"
        "(1) 用两三句话列出「可分析的项目」（例如：各产品线营收、市占率、成长率、毛利率、营收结构等）；\n"
        "(2) 从内容中抽出「最适合画成一张图」的数据，输出「一段纯 JSON」（不要 markdown 或其它文字）。\n"
        "**重要**：若使用者要求「各公司」「多间公司」或「比较多家」的指标（如总营收、毛利率、净利润、营收成长率），"
        "请产出「一张」比较图：x 轴为各公司名称，数列为使用者要求的指标（可选长条图 bar 并用 series_data 表示单一指标，或多组数列）；"
        "勿只选单一公司。若检索内容中只有一间公司资料，再产该公司图。\n"
        "JSON 格式：\n"
        "- 若有类目+数值（如产品线+营收 或 **各公司+营收**）：{\"analysis_summary\": \"可分析项目：...\", \"chart_type\": \"bar\" 或 \"line\", \"chart_title\": \"图表标题\", \"x_axis_data\": [\"类目1\", \"类目2\"], \"series_data\": [数值1, 数值2]}\n"
        "- 若为比例/结构（如市占）：{\"analysis_summary\": \"...\", \"chart_type\": \"pie\", \"chart_title\": \"...\", \"pie_data\": [{\"name\": \"A\", \"value\": 10}, ...]}\n"
        "- 若内容不足以画图：{\"analysis_summary\": \"...\", \"chart_type\": \"none\"}\n"
        "只输出一段 JSON，禁止在 JSON 前后加说明。"
    )
    prompt = f"## 使用者问题\n{question}\n\n## 检索内容\n{context}\n\n请依指示输出 analysis_summary 与图表资料的 JSON："
    try:
        out = client.models.generate_content(
            model=analysis_model,
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=system),
            **_timeout_kwargs(client, "analysis"),
        )
        text = (out.text or "").strip()
        # 去掉可能的 markdown 代码块
        if "```" in text:
            for block in re.findall(r"```(?:json)?\s*([\s\S]*?)```", text):
                text = block.strip()
                break
        data = json.loads(text)
    except Exception as e:
        logger.warning("analyze_and_chart: parse LLM output failed: %s", e, exc_info=True)
        return f"解析分析结果时发生错误：{e!s}", None

    summary = (data.get("analysis_summary") or "").strip() or "已检索到相关内容。"
    chart_type = (data.get("chart_type") or "").strip().lower()
    if chart_type == "none" or not chart_type:
        return summary + "\n\n（目前内容不足以自动产出图表，您可改说「画一张长条图，资料 [10, 20, 30]」指定数据。）", None

    # 只询问、不产图：回传分析摘要并请使用者确认后再生成
    if not generate_chart:
        return summary + "\n\n需要帮我生成图表吗？", {"asked_chart_confirmation": True, "chart_query": question}

    chart_title = (data.get("chart_title") or "资料图表").strip()
    try:
        if chart_type == "pie":
            pie_data = data.get("pie_data") or []
            if not pie_data:
                return summary + "\n\n（未抽出圆饼图资料。）", None
            option = create_chart_option(chart_type="pie", data=pie_data, title=chart_title)
            return summary + "\n\n已根据上述资料产生图表，请见下方。", {
                "chart_option": option,
                "chart_chunks": chunks,
                "chart_sources": sources,
            }
        else:
            x_axis_data = data.get("x_axis_data") or []
            series_data = data.get("series_data") or []
            if not series_data:
                return summary + "\n\n（未抽出图表数列。）", None
            option = create_chart_option(
                chart_type=chart_type,
                data=series_data,
                title=chart_title,
                x_axis_data=x_axis_data if x_axis_data else None,
            )
        return summary + "\n\n已根据上述资料产生图表，请见下方。", {
            "chart_option": option,
            "chart_chunks": chunks,
            "chart_sources": sources,
        }
    except Exception as e:
        logger.warning("analyze_and_chart: chart generation failed: %s", e, exc_info=True)
        return summary + f"\n\n图表产生时发生错误：{e!s}", None


def _decide_tool(
    client: genai.Client,
    model: str,
    question: str,
    history: List[Dict[str, Any]] | None = None,
) -> Tuple[str, Dict[str, Any]]:
    """让模型决定要呼叫哪一个 tool，以及对应的参数。

    目前支援的 tool 名称：
    - rag_search       → 问题需要根据公司文件/知识库回答（会查 RAG 并生成答案）
    - research         → 先查知识库，不足时再补网路搜寻，最后整合成一份答案（公司文件优先、必要时补外部）
    - small_talk       → 一般聊天、闲聊
    - list_sources     → 使用者想「列出知识库有哪些文件/来源」或「这个对话灌入了什么」
    - search_similar   → 使用者给一段话，想找知识库里「最相关的段落」或「出处」
    - summarize_source → 使用者想对「某一份文件/某一个来源」做摘要（需在 tool_args 给 source）
    - web_search       → 问题是即时资讯、新闻、外部资料，或 RAG 无法回答时用网路搜寻
    - scrape_url       → 使用者给一个网址，要「爬这个网页」「撷取这个 URL」的内容（tool_args 需含 url，或问题中有 URL）
    - firecrawl_search → 使用者要「搜寻并撷取」网路内容（关键字搜寻后撷取前几笔页面内容）

    回传：(tool_name, tool_args)
    """
    history = history or []

    history_blocks: list[str] = []
    for turn in history[-6:]:
        role = turn.get("role", "user")
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        label = "使用者" if role == "user" else "助理"
        history_blocks.append(f"{label}：{content}")
    history_text = "\n".join(history_blocks)

    system = (
        "你是一个工具路由器，负责决定这一轮对话要使用哪一个工具。\n"
        "目前可用的工具有：\n"
        "1) rag_search       → 问题需要根据公司文件/知识库回答\n"
        "2) research         → 先查知识库、不足再补网路，整合成一份答案（适合「公司文件优先、必要时查外部」）\n"
        "3) small_talk       → 一般聊天、闲聊\n"
        "4) list_sources     → 使用者想「列出知识库有哪些文件」或「这个对话灌入了什么」\n"
        "5) search_similar   → 使用者给一段话，想找知识库里「最相关的段落」或「出处」\n"
        "6) summarize_source → 使用者想对「某一份文件/某一个来源」做摘要；tool_args 需含 {\"source\": \"来源路径\"}\n"
        "7) web_search       → 问题是即时资讯、新闻、股价、外部事件等，需用网路搜寻\n"
        "8) scrape_url       → 使用者给网址要「爬这个网页」「撷取此 URL」；tool_args 需含 {\"url\": \"https://...\"}\n"
        "9) firecrawl_search → 使用者要「搜寻并撷取」、「从网路搜寻并撷取」某关键字或新闻等网路内容；tool_args 需含 {\"query\": \"关键字\"}。注意：问「台湾 AI 新闻」「某主题的网路内容」且明确要「撷取」时选此项，不要选 rag_search。\n"
        "10) ask_web_vs_rag → 仅在「意图模糊」时使用：使用者问新闻、最新、某主题，但没说要从「知识库」还是「网路撷取」。选此项后会由系统追问使用者要哪一种，下一轮再依回复执行。\n"
        "11) create_chart → 使用者要画图、可视化、图表；tool_args 需含 {\"chart_type\": \"bar\"或\"line\"或\"pie\"或\"scatter\", \"data\": [...]}，可选 title, series_name。\n"
        "12) analyze_and_chart → 使用者要「分析财报/资料并画图」「看可以分析什么并画图」；从知识库检索后自动分析并产出一张图，tool_args 可为 {}。\n"
        "13) financial_metrics → 使用者要「算今年 vs 去年成长」「帮我算营收成长率」「财报指标计算」；tool_args 需含 {\"revenue_this_year\": 数字, \"revenue_last_year\": 数字}，可选 gross_margin_this_year, gross_margin_last_year, net_margin_this_year, net_margin_last_year, unit（如 \"亿\"）。\n"
        "14) parse_dates_from_text → 使用者要「把文字中的日期解析出来」「这段话里有哪些日期」；tool_args 需含 {\"text\": \"要解析的文字\"}，或问题即为该段文字。\n"
        "15) generate_quarterly_plan → 使用者要「产生未来 4 季的计画表」「排程」「季度规划」；tool_args 可含 {\"topic\": \"主题\", \"start_quarter\": \"2025Q1\", \"num_quarters\": 4}。\n"
        "16) financial_report_agent → 问题明显是「财报、营收、毛利、净利、法说会、公司营运、EPS、现金流」等；交给财报专家子 Agent 回答，强调指标说明与风险提示，tool_args 可为 {}。\n"
        "17) esg_agent → 问题明显是「ESG、环境社会治理、诉讼、供应链风险、法遵、裁罚、风险揭露」等；交给 ESG／风险法遵专家子 Agent 回答，tool_args 可为 {}。\n"
        "18) data_analyst_agent → 使用者要「分析这份资料、报表摘要、数据趋势、从内容里整理数字」等；交给资料分析专家，依检索内容做数据摘要与重点发现，tool_args 可为 {}。\n"
        "19) contract_risk_agent → 【仅知识库】问题明显是「审阅合约、采购文件、标案、契约条款风险」等；交给合约／采购法遵专家，依知识库检索产出条款类型、风险等级与建议，不查司法院或外部法条，tool_args 可为 {}。\n"
        "20) tw_law_web_search → 问题明显是在询问「适用的法律条文、台湾民法／政府采购法／行政程序法等法规内容」，或提到「司法院法学资料检索系统」「judicial.gov.tw」等，需上网查台湾法律条文；会优先搜寻 judicial.gov.tw，tool_args 可含 {\"query\": \"关键字\"}。\n"
        "21) contract_risk_with_law_search → 【含法条查询】使用者要「审阅合约且结合法条查询」「合约风险评估并查相关法条」；系统会从知识库取合约、抽出法条字号、上网查司法院等、整合产出风险评估与法条重点并附 AI 自检与免责声明，tool_args 可为 {}。与 19 差异：19 仅依知识库，21 会查外部法条。\n"
        "请严格输出一段 JSON，格式例如：\n"
        '  {\"tool\": \"rag_search\", \"tool_args\": {}}\n'
        "或 {\"tool\": \"research\", \"tool_args\": {}}\n"
        "或 {\"tool\": \"web_search\", \"tool_args\": {}}\n"
        "或 {\"tool\": \"scrape_url\", \"tool_args\": {\"url\": \"https://example.com\"}}\n"
        "或 {\"tool\": \"firecrawl_search\", \"tool_args\": {\"query\": \"关键字\"}}\n"
        "或 {\"tool\": \"ask_web_vs_rag\", \"tool_args\": {\"query\": \"使用者问的主题（用于之后执行时）\"}}\n"
        "或 {\"tool\": \"create_chart\", \"tool_args\": {\"chart_type\": \"bar\", \"data\": [10,20,30], \"title\": \"营收\"}}\n"
        "或 {\"tool\": \"analyze_and_chart\", \"tool_args\": {}}\n"
        "或 {\"tool\": \"financial_metrics\", \"tool_args\": {\"revenue_this_year\": 100, \"revenue_last_year\": 80}}\n"
        "或 {\"tool\": \"parse_dates_from_text\", \"tool_args\": {\"text\": \"会议订在 2025年3月15日 与 Q2 检讨\"}}\n"
        "或 {\"tool\": \"generate_quarterly_plan\", \"tool_args\": {\"topic\": \"产品上市\", \"start_quarter\": \"2025Q1\", \"num_quarters\": 4}}\n"
        "或 {\"tool\": \"financial_report_agent\", \"tool_args\": {}}\n"
        "或 {\"tool\": \"esg_agent\", \"tool_args\": {}}\n"
        "或 {\"tool\": \"data_analyst_agent\", \"tool_args\": {}}\n"
        "或 {\"tool\": \"contract_risk_agent\", \"tool_args\": {}}\n"
        "或 {\"tool\": \"tw_law_web_search\", \"tool_args\": {\"query\": \"政府采购法 第 99 条 专案管理\"}}\n"
        "或 {\"tool\": \"contract_risk_with_law_search\", \"tool_args\": {}}\n"
        "禁止输出任何解释文字或多余内容。"
    )

    if history_text:
        prompt = f"过去对话：\n{history_text}\n\n目前使用者问题：{question}\n\n请选择最合适的工具并输出 JSON："
    else:
        prompt = f"使用者问题：{question}\n\n请选择最合适的工具并输出 JSON："

    out = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=system),
        **_timeout_kwargs(client, "router"),
    )
    text = (out.text or "").strip()

    try:
        data = json.loads(text)
        tool = str(data.get("tool") or "").strip()
        if tool not in SUPPORTED_TOOLS:
            raise ValueError("unsupported tool")
        args = data.get("tool_args") or {}
        if not isinstance(args, dict):
            args = {}
        return tool, args
    except Exception as e:
        logger.warning("tool decision parse failed, fallback to rag_search: %s", e, exc_info=True)
        return "rag_search", {}


# 使用者回复「要」「好」「生成」等即视为同意产图
_CHART_CONFIRM_PHRASES = (
    "要", "好", "生成", "帮我生成", "可以", "好呀", "好啊", "好喔", "画", "产图",
    "生成图表", "帮我画", "帮我产图", "好请", "请生成", "要的", "要啊",
)


def route_and_answer(
    *,
    question: str,
    top_k: int,
    history: List[Dict[str, Any]] | None = None,
    strict: bool = True,
    chat_id: str | None = None,
    rag_scope_chat_id: str | None = None,
    active_source: str | None = None,
    original_question: str | None = None,
    clarification_reply: str | None = None,
    chart_confirmation_question: str | None = None,
    chart_confirmation_reply: str | None = None,
) -> Tuple[str, List[str], List[Dict[str, Any]], str, Optional[Dict[str, Any]]]:
    """由总管 Agent 判断要用哪个 tool，然后回传答案。

    目前支援：rag_search、research、small_talk、list_sources、search_similar、
    summarize_source、web_search、scrape_url、firecrawl_search、ask_web_vs_rag、create_chart、analyze_and_chart。
    chat_id：可选，用于 list_sources 时只列该对话灌入的来源。
    rag_scope_chat_id：可选，若设定则 RAG/检索仅限该对话上传的 chunks，避免参杂其他来源。
    original_question / clarification_reply：当上一轮回传 ask_web_vs_rag 后，呼叫端传入
    使用者当时的问题与本轮回复（例如「网路」或「知识库」），会依此直接执行对应 tool，不再追问。
    chart_confirmation_question / chart_confirmation_reply：上一轮已回「需要帮我生成图表吗？」，
    本轮使用者回复（例如「要」「好」）时传入，会依此执行产图。
    回传：(answer, sources, chunks, tool_name, extra)。extra 在 create_chart 时为 {"chart_option": ...}，其余见各 tool。
    """
    history = history or []

    # 图表确认：上一轮已问「需要帮我生成图表吗？」，本轮使用者说要 → 直接产图
    if chart_confirmation_question and chart_confirmation_reply:
        reply = chart_confirmation_reply.strip()
        if reply and any(p in reply for p in _CHART_CONFIRM_PHRASES):
            client, llm_model = _init_llm_client()
            # 以使用者本轮的具体要求为准（例如「好画出各公司的营收、毛利率」），让检索与图表依此产出
            query = reply if reply else (chart_confirmation_question.strip() or "财报 财务 产品线 营收 市占率")
            answer, extra = _analyze_and_chart(client, llm_model, query, top_k=max(top_k, 8), generate_chart=True, chat_id=rag_scope_chat_id)
            if extra and extra.get("chart_option") and use_echarts_mcp():
                ok, b64, _err = call_echarts_mcp(extra["chart_option"], width=800, height=500, output_type="png")
                if ok and b64:
                    # 保留图表依据的检索片段，供前端展开查看
                    out_extra = {"chart_image_base64": b64}
                    if extra.get("chart_chunks") is not None:
                        out_extra["chart_chunks"] = extra["chart_chunks"]
                    if extra.get("chart_sources") is not None:
                        out_extra["chart_sources"] = extra["chart_sources"]
                    return answer, [], [], "analyze_and_chart", out_extra
            return answer, [], [], "analyze_and_chart", extra

    # 澄清回复：上一轮问了「知识库还是网路」，本轮依使用者回复直接执行
    if original_question and clarification_reply:
        reply = clarification_reply.strip().lower()
        if any(k in reply for k in ("网路", "撷取", "搜寻", "web", "firecrawl", "爬")):
            query = original_question.strip()
            limit = 5
            raw = search_and_scrape(query, limit=limit)
            if isinstance(raw, str) and ("未设定" in raw or "失败" in raw):
                return raw, [], [], "firecrawl_search", None
            if isinstance(raw, dict):
                data = raw.get("data") if isinstance(raw.get("data"), list) else raw.get("results")
                if data:
                    parts = []
                    for i, item in enumerate(data, 1):
                        if isinstance(item, dict):
                            title = item.get("title") or (item.get("metadata") or {}).get("title") or "（无标题）"
                            url_h = item.get("url") or (item.get("metadata") or {}).get("source") or ""
                            md = item.get("markdown") or item.get("content") or ""
                            parts.append(f"## [{i}] {title}\n{url_h}\n\n{md[:4000]}{'…' if len(str(md)) > 4000 else ''}")
                        else:
                            parts.append(str(item)[:2000])
                    return "\n\n---\n\n".join(parts), [], [], "firecrawl_search", None
            return _format_firecrawl_scrape_result(raw), [], [], "firecrawl_search", None
        if any(k in reply for k in ("知识库", "文件", "内部", "rag")):
            rag_state = run_rag(question=original_question, top_k=top_k, history=history, strict=False, chat_id=rag_scope_chat_id)
            return (
                rag_state.get("answer", "") or "",
                rag_state.get("sources", []) or [],
                rag_state.get("chunks", []) or [],
                "rag_search",
                None,
            )
        # 回复不明确，用原始问题再走一次正常路由
        question = original_question

    # 严格模式：直接走 rag_search，不做路由判断
    if strict:
        rag_state = run_rag(question=question, top_k=top_k, history=history, strict=True, chat_id=rag_scope_chat_id)
        answer = rag_state.get("answer", "") or ""
        sources = rag_state.get("sources", []) or []
        chunks = rag_state.get("chunks", []) or []
        return answer, sources, chunks, "rag_search", None

    # Firecrawl 意图层：先判断是否要用 Firecrawl、用哪一个（scrape_url / firecrawl_search）
    tool, tool_args = None, {}
    intent = firecrawl_intent(question)
    if intent is None:
        intent = firecrawl_intent_with_llm(question)
    if intent is not None:
        tool, tool_args = intent
    # 台湾法律／司法院检索意图：明确要「搜寻司法院法学资料检索系统」等时，强制走 tw_law_web_search，确保会用网路搜寻
    if tool is None:
        intent = tw_law_intent(question)
        if intent is not None:
            tool, tool_args = intent
    # 合约审阅＋法条查询：问题同时提到合约／审阅与法条／法律时，走「合约 RAG → 抽法条 → 查司法院 → 整合评估」
    if tool is None:
        intent = contract_risk_with_law_intent(question)
        if intent is not None:
            tool, tool_args = intent
    # 合约／采购审阅类但未命中法条查询时，保证走 contract_risk_agent（仅知识库），减少路由歧义
    if tool is None:
        intent = contract_risk_agent_intent(question)
        if intent is not None:
            tool, tool_args = intent
    if tool is None:
        client, llm_model = _init_llm_client()
        router_model = get_model_for_stage("router", llm_model)
        tool, tool_args = _decide_tool(client, router_model, question, history)

    if tool == "ask_web_vs_rag":
        # 意图模糊：追问使用者要从知识库还是网路撷取；由呼叫端（Streamlit）记住 original_question，下一轮传回
        query_for_later = (tool_args.get("query") or question).strip()
        answer = (
            "您是想从 **知识库** 查询，还是从 **网路** 搜寻并撷取最新内容？\n\n"
            "请回复「**知识库**」或「**网路**」，我就会依您的选择执行。"
        )
        # 回传时用 tool_name 标记，呼叫端可依此储存 pending_question = question（或 query_for_later）待下一轮使用
        return answer, [], [], "ask_web_vs_rag", None

    if tool == "create_chart":
        chart_type = (tool_args.get("chart_type") or "bar").strip().lower()
        data = tool_args.get("data")
        title = (tool_args.get("title") or "").strip() or None
        series_name = (tool_args.get("series_name") or "").strip() or None
        x_axis_data = tool_args.get("x_axis_data")
        if not data and question.strip():
            try:
                import json as _json
                data = _json.loads(question)
            except Exception as e:
                logger.debug("create_chart: parse question as JSON failed: %s", e)
        if not data:
            return "未提供图表资料（请在 tool_args 给 data，或问题中给 JSON 阵列）。", [], [], "create_chart", None
        try:
            option = create_chart_option(
                chart_type=chart_type,
                data=data,
                title=title,
                series_name=series_name,
                x_axis_data=x_axis_data,
            )
            if use_echarts_mcp():
                ok, b64, err = call_echarts_mcp(option, width=800, height=500, output_type="png")
                if ok and b64:
                    return "已产生图表（ECharts MCP），请见下方。", [], [], "create_chart", {"chart_image_base64": b64}
                if err:
                    pass  # 静默 fallback 到内建渲染
            return "已产生图表，请见下方。", [], [], "create_chart", {"chart_option": option}
        except Exception as e:
            logger.exception("create_chart failed")
            return f"图表产生失败：{e!s}", [], [], "create_chart", None

    if tool == "analyze_and_chart":
        query = (tool_args.get("query") or question).strip() or "财报 财务 产品线 营收 市占率"
        client, llm_model = _init_llm_client()
        # 先只分析并询问「需要帮我生成图表吗？」，不直接产图；使用者确认后由 chart_confirmation 流程产图
        answer, extra = _analyze_and_chart(client, llm_model, query, top_k=max(top_k, 8), generate_chart=False, chat_id=rag_scope_chat_id)
        return answer, [], [], "analyze_and_chart", extra

    if tool == "financial_metrics":
        rev_this = tool_args.get("revenue_this_year")
        rev_last = tool_args.get("revenue_last_year")
        gm_this = tool_args.get("gross_margin_this_year")
        gm_last = tool_args.get("gross_margin_last_year")
        nm_this = tool_args.get("net_margin_this_year")
        nm_last = tool_args.get("net_margin_last_year")
        unit = (tool_args.get("unit") or "亿").strip()
        answer = financial_metrics(
            revenue_this_year=rev_this,
            revenue_last_year=rev_last,
            gross_margin_this_year=gm_this,
            gross_margin_last_year=gm_last,
            net_margin_this_year=nm_this,
            net_margin_last_year=nm_last,
            unit=unit,
        )
        return answer, [], [], "financial_metrics", None

    if tool == "parse_dates_from_text":
        text = (tool_args.get("text") or question).strip()
        answer = parse_dates_from_text(text)
        return answer, [], [], "parse_dates_from_text", None

    if tool == "generate_quarterly_plan":
        topic = (tool_args.get("topic") or "计画").strip()
        start_q = (tool_args.get("start_quarter") or "2025Q1").strip()
        num_q = tool_args.get("num_quarters")
        try:
            num_q = int(num_q) if num_q is not None else 4
        except (TypeError, ValueError):
            num_q = 4
        num_q = max(1, min(num_q, 8))
        answer = generate_quarterly_plan(topic=topic, start_quarter=start_q, num_quarters=num_q)
        return answer, [], [], "generate_quarterly_plan", None

    if tool == "financial_report_agent":
        top_k_expert = max(top_k, int(tool_args.get("top_k") or top_k))
        answer, sources, chunks = financial_report_agent(
            question=question, top_k=top_k_expert, history=history, chat_id=rag_scope_chat_id
        )
        return answer, sources, chunks, "financial_report_agent", None

    if tool == "esg_agent":
        top_k_expert = max(top_k, int(tool_args.get("top_k") or top_k))
        answer, sources, chunks = esg_agent(
            question=question, top_k=top_k_expert, history=history, chat_id=rag_scope_chat_id
        )
        return answer, sources, chunks, "esg_agent", None

    if tool == "data_analyst_agent":
        top_k_expert = max(top_k, int(tool_args.get("top_k") or top_k))
        answer, sources, chunks = data_analyst_agent(
            question=question, top_k=top_k_expert, history=history, chat_id=rag_scope_chat_id
        )
        return answer, sources, chunks, "data_analyst_agent", None

    if tool == "contract_risk_agent":
        top_k_expert = max(top_k, int(tool_args.get("top_k") or top_k))
        answer, sources, chunks = contract_risk_agent(
            question=question, top_k=top_k_expert, history=history, strict=strict, chat_id=rag_scope_chat_id
        )
        # 从 LLM 回答 + 合约切片原文同时萃取法条引用，构建全国法规资料库连结加入 sources
        _chunks_text = "\n".join(
            c.get("text", "") for c in chunks if isinstance(c, dict)
        )
        _law_refs = _extract_law_refs_from_text(answer + "\n" + _chunks_text)
        if _law_refs:
            _law_urls = [
                f"https://law.moj.gov.tw/LawClass/LawSearchAll.aspx?kw={urllib.parse.quote(_ref, safe='')}"
                for _ref in _law_refs
            ]
            sources = list(sources) + _law_urls
            logger.info("contract_risk_agent: appended %d law ref URLs to sources", len(_law_urls))
        risk_cards = parse_risk_cards(answer)
        extra = {"risk_cards": risk_cards} if risk_cards else None
        return answer, sources, chunks, "contract_risk_agent", extra

    if tool == "contract_risk_with_law_search":
        top_k_expert = max(top_k, int(tool_args.get("top_k") or top_k))
        answer, sources, chunks = _contract_risk_with_law_search_impl(
            question=question, top_k=top_k_expert, history=history,
            chat_id=rag_scope_chat_id, active_source=active_source,
        )
        risk_cards = parse_risk_cards(answer)
        extra = {"risk_cards": risk_cards} if risk_cards else None
        return answer, sources, chunks, "contract_risk_with_law_search", extra

    if tool == "rag_search":
        rag_state = run_rag(question=question, top_k=top_k, history=history, strict=False, chat_id=rag_scope_chat_id)
        answer = rag_state.get("answer", "") or ""
        sources = rag_state.get("sources", []) or []
        chunks = rag_state.get("chunks", []) or []
        return answer, sources, chunks, "rag_search", None

    if tool == "research":
        # Research Agent：先 RAG，信心低或无结果再补网搜，最后 LLM 整合并标注来源
        client, llm_model = _init_llm_client()
        context_rag, sources_rag, chunks_rag, top_score = retrieve_only(question=question, top_k=top_k, chat_id=rag_scope_chat_id)
        threshold = float(os.getenv("RESEARCH_WEB_SCORE_THRESHOLD", "0.35"))
        need_web = (not chunks_rag) or (
            top_score is not None and top_score < threshold
        )
        context_web = _web_search(question, max_results=8) if need_web else ""

        system = (
            "你是一个研究助理，负责整合「知识库检索」与「网路搜寻」的结果回答问题。\n"
            "规则：\n"
            "1) 以知识库内容为主；若有网路搜寻结果，可补足或对照。\n"
            "2) 在回答中明确标注哪些来自「知识库」、哪些来自「网路」；若只有一方有内容，也请注明。\n"
            "3) 若有引用，请在句末或段落注明来源类型（知识库 / 网路）。\n"
            "4) 若两边都没有足够内容，请诚实说明无法回答。"
        )
        parts = ["## 问题\n" + question, "\n## 知识库检索结果\n" + (context_rag or "(无)")]
        if context_web:
            parts.append("\n## 网路搜寻结果\n" + context_web)
        prompt = "\n".join(parts) + "\n\n请整合以上内容回答问题，并标注来源（知识库 vs 网路）："
        out = client.models.generate_content(
            model=get_model_for_stage("research_generate", llm_model),
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=system),
            **_timeout_kwargs(client, "research_generate"),
        )
        answer = (out.text or "").strip()
        return answer, sources_rag, chunks_rag, "research", None

    if tool == "list_sources":
        filter_chat_id = tool_args.get("chat_id") or chat_id
        entries = list_sources(chat_id=filter_chat_id)
        if not entries:
            answer = "目前没有已灌入的来源。"
        else:
            lines = [f"- **{e.get('source', '?')}**（{e.get('chunk_count', 0)} 个片段）" for e in entries]
            answer = "知识库来源如下：\n\n" + "\n".join(lines)
        return answer, [], [], "list_sources", None

    if tool == "search_similar":
        query = (tool_args.get("query") or question).strip()
        sim_top_k = int(tool_args.get("top_k") or top_k)
        sim_top_k = min(max(sim_top_k, 1), 20)
        sources, chunks = search_similar(query_text=query, top_k=sim_top_k)
        if not chunks:
            answer = "未找到与这段话相关的段落。"
        else:
            blocks = [f"**[{c['tag']}]**\n{c['text']}" for c in chunks]
            answer = "找到以下相关段落：\n\n" + "\n\n---\n\n".join(blocks)
        return answer, sources, chunks, "search_similar", None

    if tool == "summarize_source":
        source = (tool_args.get("source") or question).strip()
        max_chunks = int(tool_args.get("max_chunks") or 50)
        max_chunks = min(max(max_chunks, 1), 100)
        answer = summarize_source(source=source, max_chunks=max_chunks)
        return answer, [], [], "summarize_source", None

    if tool == "web_search":
        query = (tool_args.get("query") or question).strip()
        max_results = min(max(int(tool_args.get("max_results") or 8), 1), 20)
        answer = _web_search(query=query, max_results=max_results)
        return answer, [], [], "web_search", None

    if tool == "tw_law_web_search":
        # 针对台湾法律／判决等问题，优先搜寻 judicial.gov.tw 网域（司法院法学资料检索系统等）
        query = (tool_args.get("query") or question).strip()
        if query:
            query = f"{query} site:judicial.gov.tw"
        max_results = min(max(int(tool_args.get("max_results") or 8), 1), 20)
        answer = _web_search(query=query, max_results=max_results)
        return answer, [], [], "tw_law_web_search", None

    if tool == "scrape_url":
        url = (tool_args.get("url") or "").strip() or _extract_url_from_text(question)
        if not url:
            answer = "未提供网址。请在问题中贴上 URL，或使用 tool_args 传入 {\"url\": \"https://...\"}。"
            return answer, [], [], "scrape_url", None
        only_main = bool(tool_args.get("only_main_content", True))
        raw = scrape_url(url, only_main_content=only_main)
        answer = _format_firecrawl_scrape_result(raw)
        return answer, [], [], "scrape_url", None

    if tool == "firecrawl_search":
        query = (tool_args.get("query") or question).strip()
        if not query:
            answer = "请提供搜寻关键字（或在问题中写明要搜寻的内容）。"
            return answer, [], [], "firecrawl_search", None
        limit = min(max(int(tool_args.get("limit") or 5), 1), 10)
        raw = search_and_scrape(query, limit=limit)
        if isinstance(raw, str) and ("未设定" in raw or "失败" in raw):
            answer = raw
        elif isinstance(raw, dict):
            data = raw.get("data") if isinstance(raw.get("data"), list) else raw.get("results")
            if data:
                parts = []
                for i, item in enumerate(data, 1):
                    if isinstance(item, dict):
                        meta = item.get("metadata") or {}
                        title = item.get("title") or meta.get("title") or "（无标题）"
                        url_h = item.get("url") or meta.get("source") or ""
                        md = item.get("markdown") or item.get("content") or ""
                        parts.append(f"## [{i}] {title}\n{url_h}\n\n{md[:4000]}{'…' if len(str(md)) > 4000 else ''}")
                    else:
                        parts.append(str(item)[:2000])
                answer = "\n\n---\n\n".join(parts)
            else:
                answer = _format_firecrawl_scrape_result(raw)
        else:
            answer = _format_firecrawl_scrape_result(raw)
        return answer, [], [], "firecrawl_search", None

    # small_talk 路径：纯 LLM 对话，不查知识库
    client, llm_model = _init_llm_client()
    history_blocks: list[str] = []
    for turn in history[-10:]:
        role = turn.get("role", "user")
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        label = "使用者" if role == "user" else "助理"
        history_blocks.append(f"{label}：{content}")
    history_text = "\n".join(history_blocks)

    system = (
        "你是一个友善的中文助理，负责一般对话、说明与简单推理。\n"
        "这个模式下你不需要引用公司内部文件，只要根据对话历史与一般常识回答即可。\n"
        "若问题明显需要公司内部资料才能准确回答，请先说明你只能根据一般知识推估。"
    )

    if history_text:
        prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}"
    else:
        prompt = f"## 问题\n{question}"

    out = client.models.generate_content(
        model=get_model_for_stage("small_talk", llm_model),
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=system),
        **_timeout_kwargs(client, "small_talk"),
    )
    answer = (out.text or "").strip()
    return answer, [], [], "small_talk", None

