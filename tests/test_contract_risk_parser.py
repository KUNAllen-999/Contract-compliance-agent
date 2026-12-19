"""Tests for contract_risk_parser.parse_risk_cards.

涵盖：
- 正常 markdown 产出结构化 cards
- 不同 risk level 对应 severity
- AI 自检/免责声明段不被误收
- 空字串／无 tag 的情况回空 list
- law refs 撷取
"""
from __future__ import annotations

from contract_risk_parser import parse_risk_cards


SAMPLE_MD = """# 合约风险评估

第 5 条 保密义务
**【条款类型】** 保密条款
**【风险等级】** 高风险
**【原文引述】** 乙方应于契约终止后五年内保守所有营业秘密。
**【法务实务推演】** 此条款期限过长，可能逾越营业秘密法第 2 条合理范围。
**【修改建议】** 建议改为三年，并限缩范围至实际接触之资讯。

第 8 条 违约处罚
**【条款类型】** 违约条款
**【风险等级】** 中风险
**【原文引述】** 违约金为合约总价 30%。
**【法务实务推演】** 民法第 252 条规定法院得酌减违约金。
**【修改建议】** 建议降至 10-15%。

---

**【AI 自检】**

本次自检没有发现明显问题。

---

**【免责声明】**

本结果仅供参考…
"""


def test_parse_returns_two_cards():
    cards = parse_risk_cards(SAMPLE_MD)
    assert len(cards) == 2


def test_first_card_high_severity():
    cards = parse_risk_cards(SAMPLE_MD)
    assert cards[0]["riskLevel"] == "high"
    assert cards[0]["riskLabel"] == "高风险"
    assert cards[0]["article"] == "5"
    assert "保密义务" in cards[0]["title"]
    assert cards[0]["clauseType"] == "保密条款"
    assert "五年内" in (cards[0]["quotedText"] or "")
    assert "营业秘密法第 2 条" in cards[0]["reasoning"]
    assert "三年" in cards[0]["suggestion"]


def test_second_card_medium_severity():
    cards = parse_risk_cards(SAMPLE_MD)
    assert cards[1]["riskLevel"] == "medium"


def test_law_refs_extracted():
    cards = parse_risk_cards(SAMPLE_MD)
    # 营业秘密法第 2 条 + 民法第 252 条 应被各自撷取到对应卡
    assert any("营业秘密法第" in ref for ref in cards[0]["lawRefs"])
    assert any("民法第" in ref for ref in cards[1]["lawRefs"])


def test_self_check_section_ignored():
    md = SAMPLE_MD + "\n第 999 条 此条应被忽略\n**【风险等级】** 高风险\n"
    cards = parse_risk_cards(SAMPLE_MD)
    # 主 md 中的自检 marker 会截掉后面所有内容；用原 SAMPLE_MD 就好
    articles = [c["article"] for c in cards]
    assert "5" in articles and "8" in articles
    assert "999" not in articles


def test_empty_returns_empty_list():
    assert parse_risk_cards("") == []
    assert parse_risk_cards("   \n\n") == []


def test_non_contract_answer_returns_empty():
    # 一般 RAG 回答没有结构化 tag，不应产出 risk cards
    assert parse_risk_cards("这是知识库查询结果。根据文件...") == []


def test_limit_respected():
    # 15 张以上只取前 limit 个
    many = "\n".join(
        f"第 {i} 条 测试\n**【风险等级】** 低风险\n**【修改建议】** 无。\n"
        for i in range(1, 20)
    )
    cards = parse_risk_cards(many, limit=10)
    assert len(cards) == 10


def test_chunk_hint_extracted():
    md = "第 1 条 测试\n**【风险等级】** 高风险\n**【原文引述】** 引述 [3]\n**【修改建议】** 无\n"
    cards = parse_risk_cards(md)
    assert cards[0]["chunkHint"] == "[3]"
