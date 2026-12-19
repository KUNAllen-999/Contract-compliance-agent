"""Firecrawl 工具：单页撷取、搜寻并撷取、整站爬取、网域对应。API key 请设于 .env 的 FIRECRAWL_API_KEY。"""
from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv


def get_firecrawl_app():
    """取得 FirecrawlApp 实例（firecrawl-py v4）；若未设定 API key 则回传 None。"""
    load_dotenv()
    api_key = os.getenv("FIRECRAWL_API_KEY")
    if not api_key:
        return None
    from firecrawl import FirecrawlApp
    return FirecrawlApp(api_key=api_key)


def scrape_url(url: str, *, only_main_content: bool = True) -> str | dict[str, Any] | Any:
    """
    撷取单一 URL 为干净 markdown（v4 API：scrape）。
    若未设定 FIRECRAWL_API_KEY 则回传错误讯息字串。
    """
    app = get_firecrawl_app()
    if app is None:
        return "未设定 FIRECRAWL_API_KEY，请在 .env 加入（可至 https://firecrawl.dev 取得）。"
    try:
        doc = app.scrape(url, only_main_content=only_main_content)
        return doc.model_dump() if hasattr(doc, "model_dump") else doc
    except Exception as e:
        return f"Firecrawl 撷取失败：{e!s}"


def search_and_scrape(query: str, *, limit: int | None = None) -> str | Any:
    """
    搜寻网路并撷取前几笔结果的 markdown（v4 API：search）。
    若未设定 FIRECRAWL_API_KEY 则回传错误讯息字串。
    """
    app = get_firecrawl_app()
    if app is None:
        return "未设定 FIRECRAWL_API_KEY，请在 .env 加入（可至 https://firecrawl.dev 取得）。"
    try:
        result = app.search(query, limit=limit)
        return result.model_dump() if hasattr(result, "model_dump") else result
    except Exception as e:
        return f"Firecrawl 搜寻/撷取失败：{e!s}"


def crawl_site(
    start_url: str,
    *,
    limit: int = 100,
    timeout: int = 300,
) -> str | dict[str, Any] | Any:
    """
    爬取整站（v4 API：crawl，会等待完成或逾时）。
    若未设定 FIRECRAWL_API_KEY 则回传错误讯息字串。
    """
    app = get_firecrawl_app()
    if app is None:
        return "未设定 FIRECRAWL_API_KEY，请在 .env 加入（可至 https://firecrawl.dev 取得）。"
    try:
        job = app.crawl(start_url, limit=limit, timeout=timeout)
        return job.model_dump() if hasattr(job, "model_dump") else job
    except Exception as e:
        return f"Firecrawl 爬取失败：{e!s}"


def map_domain(
    url: str,
    *,
    search: str | None = None,
    limit: int | None = None,
) -> str | dict[str, Any] | Any:
    """
    对网域做 URL 对应/探索（v4 API：map）。
    若未设定 FIRECRAWL_API_KEY 则回传错误讯息字串。
    """
    app = get_firecrawl_app()
    if app is None:
        return "未设定 FIRECRAWL_API_KEY，请在 .env 加入（可至 https://firecrawl.dev 取得）。"
    try:
        result = app.map(url, search=search, limit=limit)
        return result.model_dump() if hasattr(result, "model_dump") else result
    except Exception as e:
        return f"Firecrawl 对应失败：{e!s}"
