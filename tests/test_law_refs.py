"""Unit tests for _LAW_REF_PATTERN / _extract_law_refs_from_text (B4-07).

涵盖：
- 合约常见法规（劳基、公司、着作权、个资、公平法等）
- 别称（劳基法 / 劳动基准法、个资法 / 个人资料保护法、公平法 / 公平交易法）
- 条号含 dash（如劳基法 84-1）
- 条号后接「第 N 项 第 N 款」不影响抽取
- 去重（同法同条只出现一次）
- 空字串与纯文字返回 []
"""
from __future__ import annotations

from agent_router import _extract_law_refs_from_text


def test_empty_text_returns_empty() -> None:
    assert _extract_law_refs_from_text("") == []
    assert _extract_law_refs_from_text("   ") == []


def test_plain_text_no_match() -> None:
    assert _extract_law_refs_from_text("这份合约没有提到任何法条") == []


def test_civil_code() -> None:
    refs = _extract_law_refs_from_text("依民法第184条，侵权行为须负损害赔偿责任。")
    assert "民法第184条" in refs


def test_labor_standards_law_with_alias() -> None:
    """劳基法 / 劳动基准法 两种名称都要抓得到。"""
    refs = _extract_law_refs_from_text("劳基法第84条 以及 劳动基准法第14条")
    assert "劳基法第84条" in refs
    assert "劳动基准法第14条" in refs


def test_labor_standards_law_dash_article() -> None:
    """劳基法 84-1 条（有 dash）。"""
    refs = _extract_law_refs_from_text("劳基法第 84-1 条")
    # 可能被标准化为 '劳基法第84-1条'
    assert any(ref.startswith("劳基法第84-1") for ref in refs), refs


def test_copyright_and_trademark() -> None:
    text = "着作权法第 65 条与商标法第 35 条"
    refs = _extract_law_refs_from_text(text)
    assert "着作权法第65条" in refs
    assert "商标法第35条" in refs


def test_personal_data_law_aliases() -> None:
    refs = _extract_law_refs_from_text("个资法第5条、个人资料保护法第20条")
    assert "个资法第5条" in refs
    assert "个人资料保护法第20条" in refs


def test_company_law_and_fair_trade() -> None:
    text = "公司法第23条 及 公平法第20条、公平交易法第25条"
    refs = _extract_law_refs_from_text(text)
    assert "公司法第23条" in refs
    assert "公平法第20条" in refs
    assert "公平交易法第25条" in refs


def test_article_with_paragraph_and_item() -> None:
    """条号后接「第 N 项 第 N 款」仍能抽到主条号。"""
    refs = _extract_law_refs_from_text("民法第184条第1项第1款")
    assert "民法第184条" in refs


def test_dedup_same_law_same_article() -> None:
    text = "民法第184条，又说民法第184条"
    refs = _extract_law_refs_from_text(text)
    assert refs.count("民法第184条") == 1


def test_limit_max_refs() -> None:
    """最多回传 15 条（实作上限）。"""
    text = " ".join(f"民法第{i}条" for i in range(1, 30))
    refs = _extract_law_refs_from_text(text)
    assert len(refs) <= 15
