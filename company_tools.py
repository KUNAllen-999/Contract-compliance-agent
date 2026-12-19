"""对公司有用的 Tools：计算／分析、日期／排程／小帮手。

供总管 Agent 路由呼叫，测试「模型选工具 → 工具回传 → 模型整合回答」流程。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any


def _to_float(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(str(x).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def financial_metrics(
    *,
    revenue_this_year: float | int | str | None = None,
    revenue_last_year: float | int | str | None = None,
    gross_margin_this_year: float | int | str | None = None,
    gross_margin_last_year: float | int | str | None = None,
    net_margin_this_year: float | int | str | None = None,
    net_margin_last_year: float | int | str | None = None,
    unit: str = "亿",
) -> str:
    """财报指标计算：依今年／去年数据算成长率并给简单评语。

    输入至少要有「今年营收」与「去年营收」；毛利率、净利率为选填。
    回传：营收成长率、毛利率／净利率变化（若有）、以及一句简单评语。
    """
    lines: list[str] = []
    rev_this = _to_float(revenue_this_year)
    rev_last = _to_float(revenue_last_year)
    gm_this = _to_float(gross_margin_this_year)
    gm_last = _to_float(gross_margin_last_year)
    nm_this = _to_float(net_margin_this_year)
    nm_last = _to_float(net_margin_last_year)

    if rev_this is not None and rev_last is not None and rev_last != 0:
        growth = ((rev_this - rev_last) / rev_last) * 100
        lines.append(f"**营收成长率**：{growth:+.1f}%（今年 {rev_this}{unit} vs 去年 {rev_last}{unit}）")
        if growth > 10:
            lines.append("营收成长表现佳。")
        elif growth > 0:
            lines.append("营收微幅成长。")
        elif growth > -10:
            lines.append("营收略为下滑。")
        else:
            lines.append("营收明显衰退，建议关注营运状况。")
    elif rev_this is not None or rev_last is not None:
        lines.append("请同时提供「今年营收」与「去年营收」才能计算成长率。")
    else:
        lines.append("请提供 revenue_this_year 与 revenue_last_year（或问题中写明今年／去年营收数字）。")

    if gm_this is not None and gm_last is not None:
        diff = gm_this - gm_last
        lines.append(f"**毛利率变化**：{gm_this:.1f}% vs 去年 {gm_last:.1f}%（{diff:+.1f}pp）")
    if nm_this is not None and nm_last is not None:
        diff = nm_this - nm_last
        lines.append(f"**净利率变化**：{nm_this:.1f}% vs 去年 {nm_last:.1f}%（{diff:+.1f}pp）")

    return "\n\n".join(lines) if lines else "未提供足够数字，请给今年／去年营收（或毛利率、净利率）再计算。"


def parse_dates_from_text(text: str) -> str:
    """从文字中解析出所有日期，回传条列。

    支援常见格式：YYYY-MM-DD、YYYY/MM/DD、YYYY年M月D日、M月D日、Q1 2025 等。
    """
    if not text or not text.strip():
        return "未提供文字，请在问题或 tool_args 的 text 中输入要解析的内容。"

    found: list[str] = []
    t = text.strip()

    # YYYY-MM-DD, YYYY/MM/DD
    for m in re.finditer(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", t):
        y, mo, d = m.group(1), m.group(2).zfill(2), m.group(3).zfill(2)
        found.append(f"{y}-{mo}-{d}（西元年月日）")

    # YYYY年M月D日、YYYY年M月
    for m in re.finditer(r"(20\d{2})年(\d{1,2})月(\d{1,2})?日?", t):
        y, mo = m.group(1), m.group(2).zfill(2)
        d = m.group(3)
        if d:
            found.append(f"{y}年{mo}月{d}日")
        else:
            found.append(f"{y}年{mo}月")

    # M月D日（无年）
    for m in re.finditer(r"(\d{1,2})月(\d{1,2})日?", t):
        found.append(f"{m.group(1)}月{m.group(2)}日")

    # Q1 2025, 2025 Q1
    for m in re.finditer(r"(?:Q|第)?([1-4])\s*季度?\s*(20\d{2})?", t, re.IGNORECASE):
        q, y = m.group(1), m.group(2) or "（未指定年）"
        found.append(f"Q{q} {y}")

    for m in re.finditer(r"(20\d{2})\s*(?:年)?\s*Q([1-4])", t, re.IGNORECASE):
        found.append(f"{m.group(1)} Q{m.group(2)}")

    # 去重并保持顺序
    seen: set[str] = set()
    unique = []
    for x in found:
        if x not in seen:
            seen.add(x)
            unique.append(x)

    if not unique:
        return "在提供的文字中未侦测到常见日期格式（可支援 YYYY-MM-DD、YYYY年M月、Q1 2025 等）。"
    return "解析到的日期：\n\n" + "\n".join(f"- {u}" for u in unique)


def generate_quarterly_plan(
    topic: str = "计画",
    start_quarter: str = "2025Q1",
    num_quarters: int = 4,
) -> str:
    """产生未来数季的简单计画表（依主题给每季重点）。

    输入：topic（主题，如「产品上市」「预算编列」）、start_quarter（起始季度，如 2025Q1）、num_quarters（预设 4 季）。
    回传：每季一行的简单计画表，方便后续由模型整合进回答。
    """
    topic = (topic or "计画").strip()
    start_quarter = (start_quarter or "2025Q1").strip().upper()
    num_quarters = max(1, min(int(num_quarters) if isinstance(num_quarters, int) else 4, 8))

    # 解析 2025Q1 或 Q1 2025
    m = re.match(r"(20\d{2})?\s*Q([1-4])", start_quarter, re.IGNORECASE)
    if m:
        y_str, q = m.group(1), int(m.group(2))
        year = int(y_str) if y_str else datetime.now().year
    else:
        year = datetime.now().year
        q = 1

    rows: list[str] = []
    for i in range(num_quarters):
        label = f"{year} Q{q}"
        if q == 1:
            focus = "规划与启动、目标确认"
        elif q == 2:
            focus = "执行与检视、中期调整"
        elif q == 3:
            focus = "冲刺与收敛、里程碑检核"
        else:
            focus = "收尾与结案、下年度预备"
        rows.append(f"| **{label}** | {topic}：{focus} |")
        q += 1
        if q > 4:
            q = 1
            year += 1

    return f"**「{topic}」未来 {num_quarters} 季简单计画表**\n\n| 季度 | 重点 |\n|------|------|\n" + "\n".join(rows)
