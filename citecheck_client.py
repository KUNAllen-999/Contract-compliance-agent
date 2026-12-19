from __future__ import annotations

"""
CiteCheck AI client：用来检查答案中的引文／来源是否有疑虑，降低虚假引文风险。

注意：
- 这是一个「范本实作」，实际的 endpoint / payload 结构请依 CiteCheck 官方文件调整。
- 若未设定 CITECHECK_API_KEY，check_citations() 会直接回传「未启用」，不影响主流程。
"""

import os
from typing import Any, Dict, List, Optional, Tuple

import httpx
from dotenv import load_dotenv


load_dotenv()


class CiteCheckError(RuntimeError):
    """包装 CiteCheck API 相关错误。"""


def _get_config() -> Tuple[Optional[str], str, str]:
    api_key = os.getenv("CITECHECK_API_KEY") or None
    base_url = os.getenv("CITECHECK_BASE_URL", "https://api.citecheck.ai").rstrip("/")
    path = os.getenv("CITECHECK_VERIFY_PATH", "/api/verify")
    if not path.startswith("/"):
        path = "/" + path
    return api_key, base_url, path


def check_citations(
    *,
    answer: str,
    sources: List[str],
    chunks: List[Dict[str, Any]],
    timeout_sec: float = 30.0,
) -> Dict[str, Any]:
    """
    呼叫 CiteCheck AI 检查答案中的引文。

    回传统一结构，例如：
    {
        "enabled": bool,          # 是否有实际呼叫 CiteCheck
        "ok": bool | None,        # True=看起来都合理, False=有疑虑, None=未检查
        "warning": str | None,    # 给前端显示的小警语
        "detail": dict | None,    # 原始 CiteCheck 回应或解析后资讯
    }
    """
    api_key, base_url, path = _get_config()
    if not api_key:
        # 未启用 CiteCheck：保持静默，不中断主流程
        return {
            "enabled": False,
            "ok": None,
            "warning": None,
            "detail": None,
        }

    url = f"{base_url}{path}"

    payload: Dict[str, Any] = {
        # 以下栏位名称仅为示意，请依 CiteCheck 官方文件调整
        "answer": answer,
        "sources": sources,
        "chunks": chunks,
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    try:
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(url, json=payload, headers=headers)
    except Exception as e:  # pragma: no cover - 连线错误路径
        # 若 CiteCheck 出错，不要影响主流程，只回传警语给 log 用
        return {
            "enabled": True,
            "ok": None,
            "warning": f"CiteCheck 检查时发生错误：{e!s}",
            "detail": None,
        }

    try:
        data = resp.json()
    except Exception:
        data = None

    if resp.status_code >= 400:
        msg = None
        if isinstance(data, dict):
            msg = (data.get("message") or data.get("error") or "") or None
        warning = f"CiteCheck 回传错误状态码 {resp.status_code}"
        if msg:
            warning += f"：{msg}"
        return {
            "enabled": True,
            "ok": None,
            "warning": warning,
            "detail": data,
        }

    # 这里假设 CiteCheck 回传结构包含一个类似 "all_citations_valid" 的布林栏位
    ok: Optional[bool] = None
    warning: Optional[str] = None
    if isinstance(data, dict):
        ok_field = data.get("all_citations_valid")
        if isinstance(ok_field, bool):
            ok = ok_field
            if not ok:
                warning = "部分引文或来源经 CiteCheck 稽核有疑虑，请人工再次确认原始文件。"
        # 若 API 使用不同栏位名称，可在此扩充解析逻辑

    return {
        "enabled": True,
        "ok": ok,
        "warning": warning,
        "detail": data,
    }

