"""rag_common 单元测试（纯函式，不打 API）。"""
import os
from unittest.mock import patch

import pytest

from rag_common import _bm25_tokenize, _char_tokenize, chunk_text, chunk_contract_by_article, is_contract_text, format_context, stable_id


class TestChunkText:
    def test_empty(self):
        assert chunk_text("") == []
        assert chunk_text("   \n\n  ") == []

    def test_smaller_than_chunk_size(self):
        text = "一段短文字"
        out = chunk_text(text, chunk_size=900, overlap=150)
        assert len(out) == 1
        assert out[0] == text.strip()

    def test_chunk_size_and_overlap(self):
        # 造一段超过 chunk_size 的文字
        block = "a" * 500 + "\n\n" + "b" * 500
        out = chunk_text(block, chunk_size=400, overlap=50)
        assert len(out) >= 2

    def test_chunk_size_must_gt_overlap(self):
        with pytest.raises(ValueError, match="chunk_size"):
            chunk_text("x", chunk_size=100, overlap=100)

    def test_contract_dai_x_tiao_becomes_own_chunk(self):
        contract = (
            "第一条 保密义务\n乙方对所取得之机密资讯负保密义务。\n"
            "第二条 保密期间\n自签署日起生效，满五年止。\n"
            "第三条 违约责任\n违约者应赔偿全部损害。"
        )
        out = chunk_text(contract, chunk_size=1500, overlap=200)
        assert len(out) == 3
        assert out[0].startswith("第一条")
        assert out[1].startswith("第二条")
        assert out[2].startswith("第三条")

    def test_markdown_heading_clauses(self):
        contract = (
            "## 一、保密义务\n乙方应保密。\n\n"
            "## 二、保密期间\n五年。\n\n"
            "## 三、违约责任\n赔偿全部损害。"
        )
        out = chunk_text(contract, chunk_size=1500, overlap=200)
        assert len(out) == 3
        assert "保密义务" in out[0]
        assert "保密期间" in out[1]

    def test_oversized_clause_keeps_header_on_continuation(self):
        long_body = "a" * 2000
        text = f"第一条 保密义务\n{long_body}"
        out = chunk_text(text, chunk_size=800, overlap=100)
        assert len(out) >= 2
        # 续段需补上条款首行以保留脉络
        assert "第一条" in out[1]
        assert "（续）" in out[1]

    def test_clauses_merged_without_blank_line(self):
        # 某些 OCR 结果条款之间没有空行
        contract = "第一条 保密\n乙方应保密。\n第二条 期间\n五年。"
        out = chunk_text(contract, chunk_size=1500, overlap=200)
        assert len(out) == 2
        assert out[0].startswith("第一条")
        assert out[1].startswith("第二条")


class TestStableId:
    def test_deterministic(self):
        a = stable_id("s", 0, "text")
        b = stable_id("s", 0, "text")
        assert a == b

    def test_different_input_different_id(self):
        a = stable_id("s", 0, "text1")
        b = stable_id("s", 0, "text2")
        assert a != b

    def test_length(self):
        uid = stable_id("source", 3, "hello")
        assert len(uid) == 32


class TestFormatContext:
    def test_empty_matches(self):
        ctx, sources, cleaned = format_context([])
        assert ctx == ""
        assert sources == []
        assert cleaned == []

    def test_single_match(self):
        matches = [
            {"metadata": {"source": "a.txt", "chunk_index": 0, "text": "内容一"}},
        ]
        ctx, sources, cleaned = format_context(matches)
        assert "a.txt#chunk0" in ctx
        assert "[a.txt#chunk0]" in ctx
        assert sources == ["a.txt#chunk0"]
        assert len(cleaned) == 1
        assert cleaned[0]["tag"] == "a.txt#chunk0"
        assert cleaned[0]["text"] == "内容一"

    def test_skips_empty_text(self):
        matches = [
            {"metadata": {"source": "a.txt", "chunk_index": 0, "text": ""}},
        ]
        ctx, sources, cleaned = format_context(matches)
        assert sources == []
        assert cleaned == []


class TestChunkContractByArticle:
    SAMPLE_CONTRACT = (
        "合约基本资讯\n甲方：银峰资产股份有限公司\n乙方：恒耀科技整合有限公司\n\n"
        "第一条 定义\n本合约所称「系统」指依附件一所载之企业IT系统。\n\n"
        "第二条 服务范围\n乙方应依甲方需求提供以下服务：\n"
        "（一）系统设计与开发\n（二）系统整合\n（三）教育训练\n\n"
        "第三条 服务水准（SLA）\n每月可用性不低于 99.5%。\n"
        "例外排除：\n（一）72小时前通知的维护\n（二）不可抗力\n\n"
        "第四条 验收\n甲方应于交付后10个工作日内完成验收测试。\n\n"
        "第五条 保密\n双方应对下列资讯保密：\n（一）技术文件\n（二）商业机密\n（三）个人资料"
    )

    def test_each_article_is_separate_chunk(self):
        out = chunk_contract_by_article(self.SAMPLE_CONTRACT)
        # 前言 + 5 条 = 6 chunks
        assert len(out) == 6
        article_chunks = [c for c in out if "第" in c and "条" in c]
        assert len(article_chunks) == 5

    def test_articles_not_mixed(self):
        out = chunk_contract_by_article(self.SAMPLE_CONTRACT)
        third = next(c for c in out if "第三条" in c)
        # 第三条应包含 SLA 内容，不应包含第四条
        assert "99.5%" in third
        assert "第四条" not in third

    def test_full_article_content_preserved(self):
        out = chunk_contract_by_article(self.SAMPLE_CONTRACT)
        fifth = next(c for c in out if "第五条" in c)
        assert "技术文件" in fifth
        assert "商业机密" in fifth
        assert "个人资料" in fifth

    def test_long_article_subchunked_with_header(self):
        long_content = "详细说明。" * 400  # 2000 chars
        text = f"第一条 总则\n{long_content}\n\n第二条 结语\n合约终止。"
        out = chunk_contract_by_article(text, max_article_chars=500)
        sub_chunks = [c for c in out if "第一条" in c]
        assert len(sub_chunks) >= 2
        # 后续子 chunk 应带「（续）」标记
        assert any("（续）" in c for c in sub_chunks)

    def test_non_contract_falls_back_to_chunk_text(self):
        plain = "这是一份普通备忘录，没有任何条文结构。\n\n" * 10
        out = chunk_contract_by_article(plain)
        # 应退回到 chunk_text，不崩溃
        assert isinstance(out, list)
        assert len(out) >= 1

    def test_is_contract_text_detection(self):
        assert is_contract_text(self.SAMPLE_CONTRACT) is True
        assert is_contract_text("普通文字没有条文") is False
        assert is_contract_text("第一条\n第二条\n只有两条") is False  # < min_articles=3


class TestBm25Tokenize:
    def test_empty(self):
        assert _bm25_tokenize("") == []
        assert _bm25_tokenize("   ") == []

    def test_char_mode_fallback(self):
        with patch.dict(os.environ, {"BM25_TOKENIZER": "char"}):
            tokens = _bm25_tokenize("第一条 NDA 五百万")
        # 旧版 char 模式：空白为分界，连续 alnum（含中文）成一 token
        assert "NDA" in tokens
        assert "第一条" in tokens
        assert "五百万" in tokens

    def test_jieba_mode_merges_terms(self):
        pytest.importorskip("jieba")
        with patch.dict(os.environ, {"BM25_TOKENIZER": "jieba"}):
            tokens = _bm25_tokenize("管辖法院为台湾台北地方法院")
        # jieba 至少应把「管辖」或「法院」当作词；逐字模式不会出现这些多字 token
        assert any(len(t) >= 2 for t in tokens)
        # 不应包含空白
        assert all(t.strip() for t in tokens)

    def test_jieba_consistency_query_matches_doc(self):
        pytest.importorskip("jieba")
        with patch.dict(os.environ, {"BM25_TOKENIZER": "jieba"}):
            doc_tokens = set(_bm25_tokenize("乙方应对机密资讯负保密义务"))
            query_tokens = set(_bm25_tokenize("保密义务"))
        # 查询词必须能命中文件（词级一致性）
        assert query_tokens & doc_tokens

    def test_char_tokenize_pure_function(self):
        tokens = _char_tokenize("abc 123 第一条")
        assert "abc" in tokens
        assert "123" in tokens
        assert "第一条" in tokens
