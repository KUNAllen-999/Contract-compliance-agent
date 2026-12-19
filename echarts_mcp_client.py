"""从 Python 呼叫 ECharts MCP server（npx mcp-echarts）产生图表。

需安装 mcp 套件、Node.js 18+ 与 npx。设 USE_ECHARTS_MCP=1 时，Streamlit 图表路径会优先尝试此 MCP。
回传 PNG base64 或错误讯息；Streamlit 端用 st.image(io.BytesIO(base64.b64decode(...))) 显示。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from typing import Any

from dotenv import load_dotenv


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _server_params() -> tuple[str, list[str]]:
    """(command, args) 与 .cursor/mcp.json 一致，让 Streamlit 端可呼叫同一支 MCP。"""
    load_dotenv()
    if _is_windows():
        return "cmd", ["/c", "npx", "-y", "mcp-echarts"]
    return "npx", ["-y", "mcp-echarts"]


async def _call_echarts_mcp_async(
    echarts_option: dict[str, Any],
    *,
    width: int = 800,
    height: int = 500,
    output_type: str = "png",
) -> tuple[bool, str | None, str | None]:
    """呼叫 ECharts MCP 的 generate_echarts，回传 (成功?, base64 或 url, 错误讯息)。

    output_type: png | svg | option。png 时回传 base64 字串（data:image/png;base64,... 或纯 base64）。
    """
    try:
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client
        from mcp.types import ImageContent, TextContent
    except ImportError as e:
        return False, None, f"未安装 mcp 套件，无法呼叫 ECharts MCP：{e!s}"

    command, args = _server_params()
    server_params = StdioServerParameters(command=command, args=args)
    option_str = json.dumps(echarts_option, ensure_ascii=False)

    try:
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(
                    "generate_echarts",
                    arguments={
                        "echartsOption": option_str,
                        "width": width,
                        "height": height,
                        "outputType": output_type,
                        "theme": "default",
                    },
                )
                if getattr(result, "isError", False):
                    err = ""
                    for c in getattr(result, "content", []) or []:
                        if isinstance(c, TextContent):
                            err += c.text
                    return False, None, err or "MCP 回传错误"

                out_b64: str | None = None
                for content in getattr(result, "content", []) or []:
                    if isinstance(content, ImageContent):
                        data = getattr(content, "data", None)
                        if data is not None:
                            out_b64 = data if isinstance(data, str) else base64.b64encode(data).decode("ascii")
                        break
                    if isinstance(content, TextContent):
                        text = (content.text or "").strip()
                        if text.startswith("data:image"):
                            out_b64 = text.split(",", 1)[-1] if "," in text else text
                        elif text:
                            out_b64 = text
                        break
                if out_b64:
                    return True, out_b64, None
                return False, None, "MCP 未回传图片内容"
    except asyncio.TimeoutError:
        return False, None, "呼叫 ECharts MCP 逾时（请确认 Node.js/npx 可用）"
    except Exception as e:
        return False, None, f"呼叫 ECharts MCP 失败：{e!s}"


def call_echarts_mcp(
    echarts_option: dict[str, Any],
    *,
    width: int = 800,
    height: int = 500,
    output_type: str = "png",
) -> tuple[bool, str | None, str | None]:
    """同步包装：呼叫 ECharts MCP 产生图表。回传 (成功?, base64 或 None, 错误讯息)。"""
    return asyncio.run(
        _call_echarts_mcp_async(
            echarts_option,
            width=width,
            height=height,
            output_type=output_type,
        )
    )


def use_echarts_mcp() -> bool:
    """是否启用 ECharts MCP（由环境变数控制）。"""
    load_dotenv()
    return os.getenv("USE_ECHARTS_MCP", "").strip().lower() in ("1", "true", "yes")
