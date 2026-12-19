from __future__ import annotations

"""
Gavel (原 Documate) API client：用来依模板生成合约 PDF / Word。

设计目标：
- 只在这个模组集中处理 Gavel 的 HTTP 呼叫与错误处理
- 其他地方（例如未来的 company_tools / expert agent）只需要呼叫 generate_contract_file()

实际的 endpoint、payload 结构请依你的 Gavel 文件调整：
- 预设假设为 POST {GAVEL_BASE_URL}{GAVEL_GENERATE_PATH}
- body 形如：
    {
        "template_id": "...",
        "variables": {...},
        "output_format": "pdf" or "docx"
    }
你可依 Gavel 的正式文件修改此模组的 payload 组装方式。
"""

import os
from typing import Any, Dict, Literal, Optional, Tuple

import httpx
from dotenv import load_dotenv


load_dotenv()


class GavelError(RuntimeError):
    """包装 Gavel API 相关错误。"""


def _get_config() -> Tuple[str, str, str]:
    api_key = os.getenv("GAVEL_API_KEY") or ""
    base_url = os.getenv("GAVEL_BASE_URL", "https://api.gavel.io").rstrip("/")
    path = os.getenv("GAVEL_GENERATE_PATH", "/api/documents")
    if not api_key:
        raise GavelError("缺少 GAVEL_API_KEY，请在 .env 设定你的 Gavel API key。")
    if not path.startswith("/"):
        path = "/" + path
    return api_key, base_url, path


def generate_contract_file(
    *,
    template_id: str,
    variables: Dict[str, Any],
    output_format: Literal["pdf", "docx"] = "pdf",
    timeout_sec: float = 60.0,
) -> Tuple[bytes, str]:
    """
    呼叫 Gavel API 依模板产生合约档案。

    回传：(档案位元组内容, content_type)，方便之后写成档案或直接回传给前端下载。

    你可以依照自己的 Gavel API 文件调整 payload 键名，例如：
    - "template_id" / "template" / "workflow_id"
    - "variables" / "answers" / "data"
    """
    if output_format not in ("pdf", "docx"):
        raise ValueError("output_format 需为 'pdf' 或 'docx'")

    api_key, base_url, path = _get_config()
    url = f"{base_url}{path}"

    payload: Dict[str, Any] = {
        "template_id": template_id,
        "variables": variables,
        "output_format": output_format,
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/octet-stream, application/pdf, application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }

    try:
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(url, json=payload, headers=headers)
    except Exception as e:  # pragma: no cover - 连线错误路径
        raise GavelError(f"Gavel API 连线失败：{e!s}") from e

    if resp.status_code >= 400:
        # 尝试读取错误讯息
        detail: Optional[str] = None
        try:
            data = resp.json()
            detail = (data.get("message") or data.get("error") or "") if isinstance(data, dict) else None
        except Exception:
            pass
        msg = f"Gavel API 回传错误状态码 {resp.status_code}"
        if detail:
            msg += f"：{detail}"
        raise GavelError(msg)

    content_type = resp.headers.get("content-type", "")
    return resp.content, content_type

